#!/usr/bin/env python3
"""WorkBuddy account pool as one OpenAI-compatible endpoint (runs on any always-on Linux box, stdlib only).

Each account is a CodeBuddy CLI sign-in kept alive by that CLI on this machine (its own login, so signing
WorkBuddy desktop in/out elsewhere never revokes it). Every request reads the account's current token from
its auth file, so the CLI's refreshes are picked up without a restart.

  POST /v2/chat/completions   forwarded to copilot.tencent.com, streamed back as it arrives
  GET  /v2/models             the models, effort levels, image support and credit rates the CLI's cached
                              product config lists for the account in use (fixed list if none cached)
  GET  /health                accounts, cooldowns, token expiry (no secrets)
  GET  /v2/credits            each account's credit balance and packages (workbuddy.cn billing, cached 2 min)

Accounts are used one at a time (the gateway's prompt cache is per account); a rate limit (6004/429), used-up
credits (14018), 401/403 or 5xx before the first byte benches that account and the request goes to the next.
Usage per request (tokens, cache hits, credits) is appended to usage.jsonl.

Config: ~/wb-pool/config.json  {"listen": "100.x.y.z:8795", "accounts": [{"name": "...", "auth_dir": "..."}]}
Key:    ~/wb-pool/key           (clients send it as Bearer)
"""
from __future__ import annotations

import base64
import glob
import hmac
import http.client
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser(os.getenv("WB_POOL_HOME") or "~/wb-pool")
UPSTREAM_HOST = "copilot.tencent.com"
UPSTREAM_PATH = "/v2/chat/completions"
COOLDOWN = {"rate": 60, "quota": 6 * 3600, "auth": 300, "server": 15, "network": 30, "block": 60}
MAX_BODY = 32 * 1024 * 1024
_CODE = re.compile(r'"code"\s*:\s*(\d{2,6})')
_QUOTA_TEXT = re.compile(r"额度已用尽|额度.{0,6}用尽|购买加量包|quota\s*exceeded", re.I)
_RATE_TEXT = re.compile(r"频率限制|rate\s*limit|too\s*many\s*requests|请求过于频繁", re.I)
MODELS = ["deepseek-v4.1-flash", "deepseek-v4-pro", "glm-5.4", "glm-5.3", "glm-5.3-flash", "kimi-k3.1-pro",
          "hy4std", "hy4flash", "minimax-m3.1-flash"]

# credits: the billing call of the VS Code extension "CodeBuddy Usage" (same request and headers as
# providers/codebuddy/cb_credits.py; the endpoint answers 403 without them)
BILLING_HOST = "www.workbuddy.cn"
BILLING_PATH = "/billing/meter/get-user-resource"
PACKAGE_CODES = ["TCACA_code_008_cfWoLwvjU4", "TCACA_code_009_0XmEQc2xOf", "TCACA_code_038_OhvqZtiPKr",
                 "TCACA_code_007_nzdH5h4Nl0", "TCACA_code_028_NtpWi0jzXs", "TCACA_code_029_6wCGEWquYy",
                 "TCACA_code_030_BjSt89qTvr"]
CREDITS_TTL = 120
_credits: dict[str, tuple[float, dict]] = {}  # account name -> (fetched, summary)

_lock = threading.Lock()
_bench: dict[str, tuple[float, str]] = {}  # name -> (until, why)
_cache: dict[str, tuple[float, dict]] = {}  # auth file -> (mtime, session)


def log(msg: str) -> None:
    print(time.strftime("%m-%d %H:%M:%S"), msg, file=sys.stderr, flush=True)


def load_config() -> dict:
    with open(os.path.join(HOME, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def claims(token: str) -> dict:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


def session_for(account: dict) -> dict | None:
    """The account's current sign-in (re-read when the CLI rewrites the file)."""
    files = sorted(glob.glob(os.path.join(os.path.expanduser(account["auth_dir"]), "*.info")))
    best = None
    for path in files:
        try:
            mtime = os.path.getmtime(path)
            cached = _cache.get(path)
            if not cached or cached[0] != mtime:
                with open(path, encoding="utf-8") as f:
                    _cache[path] = (mtime, json.load(f))
            s = _cache[path][1]
        except (OSError, ValueError):
            continue
        token = (s.get("auth") or {}).get("accessToken")
        if not isinstance(token, str):
            continue
        nick = (s.get("account") or {}).get("nickname")
        if account.get("nickname") and nick != account["nickname"]:
            continue
        exp = claims(token).get("exp") or 0
        if best is None or exp > best["exp"]:
            best = {"token": token, "exp": exp, "sub": claims(token).get("sub"), "session": s}
    return best


_AUTH_TAIL = os.path.join(".local", "share", "CodeBuddyExtension")


def catalog_glob(account: dict) -> str:
    """Where the CLI that keeps this account signed in caches its product config: the same HOME as the
    sign-in (``<home>/.local/share/CodeBuddyExtension/...`` -> ``<home>/.codebuddy/local_storage``), or the
    account's ``catalog`` setting."""
    if account.get("catalog"):
        return os.path.expanduser(account["catalog"])
    auth = os.path.expanduser(account["auth_dir"]).replace("\\", "/")
    tail = _AUTH_TAIL.replace("\\", "/")
    home = auth.split("/" + tail)[0] if ("/" + tail) in auth else os.path.expanduser("~")
    return os.path.join(home, ".codebuddy", "local_storage", "*.info")


def model_entry(m: dict) -> dict:
    """One model of the CLI's product config as an OpenAI-style model with CodeBuddy's extras."""
    r = m.get("reasoning") if isinstance(m.get("reasoning"), dict) else {}
    efforts = r.get("supportedEfforts") or ([r["effort"]] if r.get("effort") else [])
    return {"id": m.get("id"), "object": "model", "owned_by": "workbuddy", "name": m.get("name") or m.get("id"),
            "efforts": [str(e) for e in efforts],
            "can_disable_thinking": bool(r.get("canDisableThinking") or m.get("canDisableThinking")),
            "supports_images": bool(m.get("supportsImages")), "credits": m.get("credits"),
            "context_length": context_length(m), "max_output": _int(m.get("maxOutputTokens"))}


def _int(value) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def context_length(m: dict) -> int | None:
    """The window a plain request gets: ``contextWindow.defaultLength`` when the model has selectable
    lengths (the longer ones are opt-in), else ``maxInputTokens``."""
    cw = m.get("contextWindow") if isinstance(m.get("contextWindow"), dict) else {}
    return _int(cw.get("defaultLength")) or _int(m.get("maxInputTokens"))


def parse_catalog(items, user_id: str | None) -> list[dict] | None:
    """The models the CLI agent offers this user, from one cached product-config file (a list of
    ``{userId, data: {agents, models}}``); None when the file holds no catalog for that user."""
    for it in items if isinstance(items, list) else [items]:
        data = it.get("data") if isinstance(it, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            continue
        if user_id and it.get("userId") and it.get("userId") != user_id:
            continue
        offered = next((a.get("models") for a in data.get("agents") or []
                        if isinstance(a, dict) and a.get("name") == "cli" and a.get("models")), None)
        models = [m for m in data["models"] if isinstance(m, dict) and m.get("id")]
        if offered:
            order = {mid: i for i, mid in enumerate(offered)}
            models = sorted((m for m in models if m["id"] in order), key=lambda m: order[m["id"]])
        return [model_entry(m) for m in models]
    return None


def catalog_for(account: dict, user_id: str | None) -> list[dict] | None:
    """Newest cached catalog for this account's user (the CLI refreshes it on every start)."""
    best = None
    for path in glob.glob(catalog_glob(account)):
        try:
            mtime = os.path.getmtime(path)
            if best and mtime <= best[0]:
                continue
            with open(path, encoding="utf-8") as f:
                found = parse_catalog(json.load(f), user_id)
        except (OSError, ValueError):
            continue
        if found:
            best = (mtime, found)
    return best[1] if best else None


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def summarize_credits(items: list[dict]) -> dict:
    """Totals the way the extension shows them (cb_credits.summarize): current-cycle numbers when present,
    the total only over packages that still have credits."""
    remain = total = 0.0
    packages = []
    for a in items:
        if a.get("CycleCapacityRemainPrecise") is not None and a.get("CycleCapacitySizePrecise") is not None:
            left, size = _num(a["CycleCapacityRemainPrecise"]), _num(a["CycleCapacitySizePrecise"])
        else:
            left, size = _num(a.get("CapacityRemainPrecise")), _num(a.get("CapacitySizePrecise"))
        remain += left
        if left > 0:
            total += size
        packages.append({"name": a.get("PackageName") or a.get("PackageCode") or "?", "left": left, "size": size,
                         "expires": a.get("CycleEndTime") or ""})
    packages.sort(key=lambda p: (p["left"] <= 0, str(p["expires"])))
    return {"remain": remain, "total": total, "packages": packages}


def credits_for(account: dict) -> dict:
    """{name, remain, total, packages} for one account, or {name, error}; cached CREDITS_TTL seconds."""
    name = account["name"]
    with _lock:
        hit = _credits.get(name)
    if hit and time.time() - hit[0] < CREDITS_TTL:
        return hit[1]
    s = session_for(account)
    if not s:
        return {"name": name, "error": "not signed in"}
    body = json.dumps({"PageNumber": 1, "PageSize": 200, "ProductCode": "p_tcaca", "Status": [0, 3],
                       "OnlyValidPeriod": True, "PackageCodes": PACKAGE_CODES, "NeedInUsage": True})
    headers = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/153.0.0.0 Safari/537.36", "authorization": "Bearer " + s["token"],
               "accept": "application/json, text/plain, */*", "content-type": "application/json",
               "origin": "https://" + BILLING_HOST, "referer": f"https://{BILLING_HOST}/profile/plans-usage",
               "x-client-platform": "web"}
    try:
        conn = http.client.HTTPSConnection(BILLING_HOST, timeout=15)
        conn.request("POST", BILLING_PATH, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        if resp.status != 200:
            return {"name": name, "error": f"billing HTTP {resp.status}"}
        items = ((((json.loads(raw) or {}).get("data") or {}).get("Response") or {}).get("Data") or {}).get("Accounts") or []
    except (OSError, ValueError) as exc:
        return {"name": name, "error": type(exc).__name__}
    out = {"name": name, **summarize_credits(items)}
    with _lock:
        _credits[name] = (time.time(), out)
    return out


def classify(status: int, text: str) -> str | None:
    """Why this account should be benched, or None when the error belongs to the request."""
    m = _CODE.search(text or "")
    code = int(m.group(1)) if m else 0
    if code == 14018 or _QUOTA_TEXT.search(text or ""):
        return "quota"
    if code == 6004 or status == 429 or _RATE_TEXT.search(text or ""):
        return "rate"
    if code == 11128:
        return "block"
    if status in (401, 403):
        return "auth"
    if status >= 500:
        return "server"
    return None


def candidates(accounts: list[dict]) -> list[dict]:
    now = time.time()
    with _lock:
        ready = [a for a in accounts if _bench.get(a["name"], (0, ""))[0] <= now]
    return ready or sorted(accounts, key=lambda a: _bench.get(a["name"], (0, ""))[0])  # all benched: soonest first


def bench(name: str, why: str) -> None:
    with _lock:
        _bench[name] = (time.time() + COOLDOWN[why], why)
    log(f"bench {name}: {why} for {COOLDOWN[why]}s")


def assemble(lines) -> dict:
    """One chat.completion dict from SSE lines of a chat/completions stream."""
    text, reasoning, calls = [], [], {}
    finish = usage = model = ident = None
    for line in lines:
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        model, ident = chunk.get("model") or model, chunk.get("id") or ident
        usage = chunk.get("usage") or usage
        for choice in chunk.get("choices") or ():
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            text.append(delta.get("content") or "")
            reasoning.append(delta.get("reasoning_content") or "")
            for tc in delta.get("tool_calls") or ():
                slot = calls.setdefault(tc.get("index") or 0, {"id": None, "name": "", "arguments": ""})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["name"] += fn.get("name") or ""
                slot["arguments"] += fn.get("arguments") or ""
    message = {"role": "assistant", "content": "".join(text) or None}
    if any(reasoning):
        message["reasoning_content"] = "".join(reasoning)
    if calls:
        message["tool_calls"] = [{"id": c["id"] or f"call_{i}", "type": "function",
                                  "function": {"name": c["name"], "arguments": c["arguments"]}}
                                 for i, c in sorted(calls.items())]
    return {"id": ident, "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": message,
                         "finish_reason": finish or ("tool_calls" if calls else "stop")}],
            "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


def record_usage(name: str, model: str, usage: dict, effort: str | None = None) -> None:
    row = {"ts": int(time.time()), "account": name, "model": model, "effort": effort,
           **{k: usage.get(k) for k in ("prompt_tokens", "prompt_cache_hit_tokens", "completion_tokens",
                                       "completion_thinking_tokens", "credit")}}
    try:
        with open(os.path.join(HOME, "usage.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # stream until close; no chunked framing to get wrong
    server_version = "wb-pool"

    def log_message(self, fmt, *args):  # quiet default access log
        pass

    def _json(self, status: int, obj) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        raw = self.headers.get("Authorization") or self.headers.get("x-api-key") or ""
        supplied = raw[7:] if raw.startswith("Bearer ") else raw
        return hmac.compare_digest(supplied.encode(), self.server.key.encode())

    def do_GET(self):
        if not self._authorized():
            return self._json(401, {"error": "invalid pool key"})
        if self.path.rstrip("/").endswith("/models"):
            # the catalog of the account requests go to first (catalogs differ per account), else the fixed list
            for a in candidates(load_config()["accounts"]):
                sess = session_for(a)
                found = catalog_for(a, sess and sess.get("sub"))
                if found:
                    return self._json(200, {"object": "list", "account": a["name"], "data": found})
            return self._json(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in MODELS]})
        if self.path.rstrip("/").endswith("/credits"):
            return self._json(200, {"accounts": [credits_for(a) for a in load_config()["accounts"]]})
        if self.path.rstrip("/") == "/health":
            now, out = time.time(), []
            for a in load_config()["accounts"]:
                s = session_for(a)
                until, why = _bench.get(a["name"], (0, ""))
                out.append({"name": a["name"], "signed_in": bool(s),
                            "token_expires": time.strftime("%Y-%m-%d %H:%M", time.localtime(s["exp"])) if s else None,
                            "benched": why if until > now else None, "benched_for_s": max(0, int(until - now))})
            return self._json(200, {"accounts": out})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._authorized():
            return self._json(401, {"error": "invalid pool key"})
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self._json(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._json(413 if length > MAX_BODY else 400, {"error": "bad body length"})
        body = self.rfile.read(length)
        wants_stream = True
        self.effort = None
        try:
            payload = json.loads(body)
            model = str(payload.get("model") or "")
            nested = payload.pop("reasoning", None)  # OpenRouter-style {"effort": ...}: the gateway reads only
            if isinstance(nested, dict) and nested.get("effort") and not payload.get("reasoning_effort"):
                payload["reasoning_effort"] = str(nested["effort"])  # top-level reasoning_effort
            self.effort = payload.get("reasoning_effort")
            if not payload.get("stream"):  # the gateway refuses non-streaming calls (11101): stream, then assemble
                wants_stream = False
                payload["stream"] = True
                payload["stream_options"] = {**(payload.get("stream_options") or {}), "include_usage": True}
            body = json.dumps(payload).encode()
        except (ValueError, AttributeError):
            model = ""
        accounts = load_config()["accounts"]
        last = (502, b'{"error": "no WorkBuddy account available"}', "application/json")
        for account in candidates(accounts):
            s = session_for(account)
            if not s:
                bench(account["name"], "auth")
                continue
            headers = {"Authorization": "Bearer " + s["token"], "Content-Type": "application/json",
                       "Accept": "text/event-stream", "Accept-Encoding": "identity", "X-Product": "personal"}
            if s.get("sub"):
                headers["X-User-Id"] = str(s["sub"])
            conn = http.client.HTTPSConnection(UPSTREAM_HOST, timeout=600)
            try:
                conn.request("POST", UPSTREAM_PATH, body=body, headers=headers)
                resp = conn.getresponse()
            except OSError as exc:
                conn.close()
                bench(account["name"], "network")
                last = (502, json.dumps({"error": f"upstream unreachable: {exc}"}).encode(), "application/json")
                continue
            if resp.status >= 400:
                text = resp.read()
                conn.close()
                why = classify(resp.status, text.decode("utf-8", "replace"))
                last = (resp.status, text, resp.getheader("Content-Type") or "application/json")
                if why:
                    bench(account["name"], why)
                    continue
                break  # the request itself is wrong: same answer from every account
            if wants_stream:
                self._relay(account["name"], model, resp, conn)
            else:
                self._assemble(account["name"], model, resp, conn)
            return
        status, text, ctype = last
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    def _assemble(self, name: str, model: str, resp, conn) -> None:
        """Read the whole stream and answer with one chat.completion (for non-streaming callers)."""
        try:
            raw = resp.read()
        finally:
            conn.close()
        completion = assemble(raw.decode("utf-8", "replace").splitlines())
        if completion.get("usage"):
            record_usage(name, model, completion["usage"], self.effort)
        self._json(200, completion)

    def _relay(self, name: str, model: str, resp, conn) -> None:
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.getheader("Content-Type") or "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-WorkBuddy-Account", name)
        self.end_headers()
        tail = b""
        usage = None
        try:
            while True:
                chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
                tail = (tail + chunk)[-16384:]
                if b'"usage"' in chunk or b'"usage"' in tail:
                    for line in tail.split(b"\n"):
                        if line.startswith(b"data:") and b'"usage"' in line:
                            try:
                                u = json.loads(line[5:]).get("usage")
                                if u:
                                    usage = u
                            except ValueError:
                                pass
        except (BrokenPipeError, ConnectionResetError):
            log(f"{name}: client went away, closing upstream")  # stop generation (and billing) upstream
        finally:
            conn.close()
        if usage:
            record_usage(name, model, usage, self.effort)


def main() -> None:
    cfg = load_config()
    host, port = cfg.get("listen", "127.0.0.1:8795").rsplit(":", 1)
    with open(os.path.join(HOME, "key"), encoding="utf-8") as f:
        key = f.read().strip()
    server = ThreadingHTTPServer((host, int(port)), Handler)
    server.key = key
    server.daemon_threads = True
    log(f"wb-pool on {host}:{port}, accounts: {', '.join(a['name'] for a in cfg['accounts'])}")
    server.serve_forever()


if __name__ == "__main__":
    main()
