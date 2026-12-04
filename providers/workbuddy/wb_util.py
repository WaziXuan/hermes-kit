"""Pure helpers for the WorkBuddy provider (no Hermes imports, so tests run without Hermes).

The WorkBuddy gateway (copilot.tencent.com/v2) speaks OpenAI chat/completions with native tool calls.
What it adds on top, learned the hard way:

* error codes in the body, often without a matching HTTP status:
  6004 = rate limited, 14018 = credits used up, 11128 = "unapproved channel" (the request text looks
  like an unofficial client; not the key's fault);
* it rejects ``developer`` messages and conversations whose first message is not ``system``.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

DIRECT_URL = "https://copilot.tencent.com/v2"
# WORKBUDDY_BASE_URL (Hermes .env) = your own account pool (pool/wb_pool.py), which holds every account's
# own CLI sign-in; unset = straight to the gateway with the keys in Hermes' credential pool
BASE_URL = (os.getenv("WORKBUDDY_BASE_URL") or DIRECT_URL).rstrip("/")
DEFAULT_MODEL = "deepseek-v4.1-flash"
EFFORT_LADDER = ("low", "medium", "high", "xhigh", "max")
_EFFORT_ALIASES = {"none": "low", "minimal": "low", "ultra": "max"}
DEFAULT_EFFORT = "high"

# Same plan, same models as the CodeBuddy CLI; used until that cache exists.
FALLBACK_MODELS = (
    "deepseek-v4.1-flash", "deepseek-v4-pro", "glm-5.4", "glm-5.3", "glm-5.3-flash", "kimi-k3.1-pro",
    "hy4std", "hy4flash", "minimax-m3.1-flash",
)

RATE_LIMIT_CODE, QUOTA_CODE, CHANNEL_CODE = 6004, 14018, 11128
_RATE_TEXT = re.compile(r"频率限制|rate\s*limit|too\s*many\s*requests|请求过于频繁", re.I)
_QUOTA_TEXT = re.compile(r"额度已用尽|额度.{0,6}用尽|购买加量包|quota\s*exceeded", re.I)
_CHANNEL_TEXT = re.compile(r"unapproved channel|渠道校验", re.I)
_CODE = re.compile(r'"code"\s*:\s*(\d{2,6})')


def body_text(body: Any, message: Any = "") -> str:
    if isinstance(body, (dict, list)):
        try:
            body = json.dumps(body, ensure_ascii=False)
        except (TypeError, ValueError):
            body = str(body)
    return f"{body or ''} {message or ''}"


def body_code(text: str) -> int:
    m = _CODE.search(text)
    return int(m.group(1)) if m else 0


def classify(status: int | None, body: Any = None, message: Any = "") -> dict | None:
    """Hermes FailoverReason for a WorkBuddy failure, or None to leave it to Hermes.

    billing -> the pool benches this key for long and moves to the next one; rate_limit -> short
    cooldown, next key; upstream_blocked -> the key is fine, the request text was refused."""
    text = body_text(body, message)
    code = body_code(text)
    if code == CHANNEL_CODE or _CHANNEL_TEXT.search(text):
        return {"reason": "upstream_blocked"}
    if code == QUOTA_CODE or _QUOTA_TEXT.search(text):
        return {"reason": "billing"}
    if code == RATE_LIMIT_CODE or (status != 429 and _RATE_TEXT.search(text)):
        return {"reason": "rate_limit"}
    return None


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def guard_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Shape the conversation the way the gateway accepts: developer text folded into the first system
    message, that system message first. Message contents are not reworded."""
    if not messages:
        return messages
    developer = [m for m in messages if isinstance(m, dict) and m.get("role") == "developer"]
    rest = [m for m in messages if not (isinstance(m, dict) and m.get("role") == "developer")]
    idx = next((i for i, m in enumerate(rest) if isinstance(m, dict) and m.get("role") == "system"), -1)
    if idx == -1 and not developer and rest and rest[0].get("role") != "system":
        return messages  # no system prompt at all: leave it (Hermes always sends one)
    system = dict(rest.pop(idx)) if idx != -1 else {"role": "system", "content": ""}
    if developer:
        extra = "\n\n".join(t for t in (_text_of(m.get("content")) for m in developer) if t)
        if isinstance(system.get("content"), list):
            system["content"] = [*system["content"], {"type": "text", "text": extra}]
        else:
            system["content"] = "\n\n".join(t for t in (_text_of(system.get("content")), extra) if t)
    return [system, *rest]


def token_claims(token: str) -> dict[str, Any]:
    """Claims of a WorkBuddy sign-in token (a JWT); {} for API keys (ck_…) and anything unreadable."""
    import base64

    parts = str(token or "").split(".")
    if len(parts) != 3 or not parts[0].startswith("eyJ"):
        return {}
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def account_headers(token: str) -> dict[str, str]:
    """Headers the WorkBuddy client sends with this credential: a sign-in token names its account
    (X-User-Id = the token's ``sub``, product personal); an API key (ck_…) is product SaaS."""
    if str(token or "").startswith("ck_"):
        return {"X-Product": "SaaS"}
    sub = token_claims(token).get("sub")
    return {"X-User-Id": str(sub), "X-Product": "personal"} if sub else {}


def assemble(chunks: Iterable[Any]) -> Any:
    """One chat completion from a stream of chunks (the gateway refuses non-streaming requests, 11101)."""
    from types import SimpleNamespace as NS

    text, reasoning, calls = [], [], {}
    finish, usage, model, ident = None, None, None, None
    for chunk in chunks:
        model = getattr(chunk, "model", None) or model
        ident = getattr(chunk, "id", None) or ident
        usage = getattr(chunk, "usage", None) or usage
        for choice in getattr(chunk, "choices", None) or ():
            finish = getattr(choice, "finish_reason", None) or finish
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue
            text.append(getattr(delta, "content", None) or "")
            extra = getattr(delta, "model_extra", None) or {}
            reasoning.append(getattr(delta, "reasoning_content", None) or extra.get("reasoning_content") or "")
            for tc in getattr(delta, "tool_calls", None) or ():
                slot = calls.setdefault(getattr(tc, "index", 0) or 0, {"id": None, "name": "", "arguments": ""})
                slot["id"] = getattr(tc, "id", None) or slot["id"]
                fn = getattr(tc, "function", None)
                if fn is not None:
                    slot["name"] += getattr(fn, "name", None) or ""
                    slot["arguments"] += getattr(fn, "arguments", None) or ""
    tool_calls = [NS(id=c["id"] or f"call_{i}", type="function", function=NS(name=c["name"], arguments=c["arguments"]))
                  for i, c in sorted(calls.items())] or None
    message = NS(role="assistant", content="".join(text) or None, tool_calls=tool_calls,
                 reasoning_content="".join(reasoning) or None, reasoning="".join(reasoning) or None,
                 reasoning_details=None)
    if usage is None:
        usage = NS(prompt_tokens=0, completion_tokens=0, total_tokens=0,
                   prompt_tokens_details=NS(cached_tokens=0))
    return NS(id=ident, object="chat.completion", model=model, usage=usage,
              choices=[NS(index=0, message=message, finish_reason=finish or ("tool_calls" if tool_calls else "stop"))])


def normalize_effort(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    text = _EFFORT_ALIASES.get(text, text)
    return text if text in EFFORT_LADDER else None


def effort_for(reasoning_config: Any, offered: Iterable[str] | None) -> str | None:
    """Effort to send: Hermes' request clamped down to what the model offers (highest not above it).
    A request below every listed level is sent as asked: the CLI catalog lists only what its picker shows
    (Hy4 Flash: just "high"), while the gateway itself accepts low/none and thinks far less."""
    if isinstance(reasoning_config, dict) and (reasoning_config.get("enabled") is False
                                               or str(reasoning_config.get("effort") or "").lower() == "none"):
        return "none"  # thinking off: every model on the gateway accepts it (tested 2026-12-04)
    want = normalize_effort(reasoning_config.get("effort") if isinstance(reasoning_config, dict) else None)
    want = want or normalize_effort(os.getenv("WORKBUDDY_EFFORT")) or DEFAULT_EFFORT
    levels = [e for e in EFFORT_LADDER if e in {str(o).lower() for o in (offered or ())}]
    if not levels:
        return want
    rank = EFFORT_LADDER.index(want)
    below = [e for e in levels if EFFORT_LADDER.index(e) <= rank]
    return below[-1] if below else want


def _cache_dir() -> Path:
    home = os.getenv("HERMES_HOME") or str(Path(os.getenv("LOCALAPPDATA") or Path.home()) / "hermes")
    return Path(home) / "cache"


def models_cache() -> Path:
    """This provider's own catalog, fetched from the pool's /models (the plan's real list)."""
    return _cache_dir() / "workbuddy-models.json"


def legacy_models_cache() -> Path:
    """The CodeBuddy CLI provider's table: same plan, same models; used until the pool has answered once."""
    return _cache_dir() / "codebuddy-models.json"


def load_models(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """``{id: {name, efforts, can_disable_thinking, supports_images, credits, context_length, max_output}}``: the pool's catalog, else the
    CodeBuddy CLI provider's cache, else empty."""
    for candidate in ([path] if path else [models_cache(), legacy_models_cache()]):
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data:
            return data
    return {}


def catalog_table(payload: Any) -> dict[str, dict[str, Any]]:
    """A pool ``/models`` answer as this provider's table; {} when it carries no catalog (plain id list)."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    table: dict[str, dict[str, Any]] = {}
    for m in rows if isinstance(rows, list) else []:
        if isinstance(m, dict) and m.get("id") and "efforts" in m:
            table[str(m["id"])] = {k: m.get(k) for k in ("name", "efforts", "can_disable_thinking",
                                                           "supports_images", "credits", "context_length",
                                                           "max_output")}
    return table


def save_models(table: dict[str, dict[str, Any]], path: Path | None = None) -> bool:
    if not table:
        return False
    target = path or models_cache()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(target)
        return True
    except OSError:
        return False


def models_stale(max_age_s: float = 6 * 3600, path: Path | None = None) -> bool:
    try:
        import time
        return time.time() - (path or models_cache()).stat().st_mtime > max_age_s
    except OSError:
        return True


def rate_badge(credits: Any) -> str:
    """The catalog's "x0.11 credits" as the picker badge "×0.11" ("×0" for a free model); "" if unknown."""
    m = re.search(r"(\d+(?:\.\d+)?)", str(credits or ""))
    if not m:
        return ""
    value = float(m.group(1))
    return "×0" if value == 0 else f"×{m.group(1)}"


def rates_table(table: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {mid: badge for mid, entry in table.items() if (badge := rate_badge((entry or {}).get("credits")))}


def _kit_dirs() -> list[Path]:
    """hermes-kit checkouts this provider may run beside: next to this file (a checkout, tests), then the
    installed plugin (Hermes runs providers from a runtime copy)."""
    dirs = [Path(__file__).resolve().parent.parent.parent]
    home = os.getenv("HERMES_HOME") or str(Path(os.getenv("LOCALAPPDATA") or Path.home()) / "hermes")
    dirs.append(Path(home) / "plugins" / "hermes-kit")
    return dirs


def write_rates_plugin(table: dict[str, dict[str, Any]], home: Path | None = None) -> bool:
    """(Re)write Desktop's codebuddy-rates plugin with the catalog's credit rates. Only where Desktop keeps
    plugins (<hermes home>/desktop-plugins exists) and only when the table changed."""
    rates = rates_table(table)
    if not rates:
        return False
    home = home or _cache_dir().parent
    plugins = home / "desktop-plugins"
    if not plugins.is_dir():
        return False
    template = next((d / "desktop-plugins" / "codebuddy-rates" / "plugin.template.js" for d in _kit_dirs()
                     if (d / "desktop-plugins" / "codebuddy-rates" / "plugin.template.js").is_file()), None)
    if template is None:
        return False
    js = template.read_text(encoding="utf-8").replace("/*__RATES__*/{}", json.dumps(rates, ensure_ascii=False))
    target = plugins / "codebuddy-rates" / "plugin.js"
    try:
        if target.is_file() and target.read_text(encoding="utf-8") == js:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(js, encoding="utf-8")
        return True
    except OSError:
        return False
