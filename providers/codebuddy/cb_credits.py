"""CodeBuddy credits (积分) for Hermes' account-usage hook — same data as the VS Code extension
"CodeBuddy Usage" (wwenc6621.codebuddy-usage): POST www.workbuddy.cn/billing/meter/get-user-resource.

Auth, first usable of:
  1. env CODEBUDDY_ACCESS_TOKEN;
  2. the CodeBuddy CLI's own sign-in, plain JSON kept fresh by the CLI:
     %LOCALAPPDATA%/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info (then workbuddy-desktop.info);
  3. the sign-in a VS Code-based IDE keeps in its SecretStorage (Electron safeStorage: Local State's os_crypt key,
     unwrapped with DPAPI, then AES-256-GCM over the "v10" blob in User/globalStorage/state.vscdb).
The token never leaves this process except as the Bearer header to workbuddy.cn, and is never logged or cached.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

API_BASE = os.getenv("CODEBUDDY_API_BASE", "https://www.workbuddy.cn").rstrip("/")
# Same host list as the VS Code extension; the most recently written state.vscdb wins.
PRODUCTS = ("Code", "Code - Insiders", "CodeBuddy", "CodeBuddy CN", "Cursor", "Trae", "Trae CN", "Windsurf",
            "VSCodium", "Qoder", "Antigravity")
# Package codes the extension asks for (personal trial, invite/fission packs, paid tiers).
PACKAGE_CODES = ["TCACA_code_008_cfWoLwvjU4", "TCACA_code_009_0XmEQc2xOf", "TCACA_code_038_OhvqZtiPKr",
                 "TCACA_code_007_nzdH5h4Nl0", "TCACA_code_028_NtpWi0jzXs", "TCACA_code_029_6wCGEWquYy",
                 "TCACA_code_030_BjSt89qTvr"]
SECRET_SQL = "select value from ItemTable where key like '%new.accessToken%' order by rowid"
_TOKEN_RE = re.compile(r'"(?:accessToken|access_token)":"([^"]+)"')


def _dpapi_unprotect(blob: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(blob, len(blob))
    src, out = Blob(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _jwt_exp(token: str) -> float | None:
    try:
        part = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("exp"))
    except Exception:
        return None


def _host_dirs() -> list[Path]:
    appdata = Path(os.getenv("APPDATA") or Path.home() / "AppData" / "Roaming")
    dirs = [appdata / p for p in PRODUCTS if (appdata / p / "User" / "globalStorage" / "state.vscdb").exists()]
    return sorted(dirs, key=lambda d: (d / "User" / "globalStorage" / "state.vscdb").stat().st_mtime, reverse=True)


def _tokens_from_host(host: Path) -> list[str]:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    state = json.loads((host / "Local State").read_text(encoding="utf-8"))
    wrapped = base64.b64decode(state["os_crypt"]["encrypted_key"])
    key = _dpapi_unprotect(wrapped[5:] if wrapped[:5] == b"DPAPI" else wrapped)
    db = host / "User" / "globalStorage" / "state.vscdb"
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        raws = [r[0] for r in con.execute(SECRET_SQL)]
    finally:
        con.close()
    tokens = []
    for raw in reversed(raws):
        try:
            data = bytes(json.loads(raw)["data"])
            if data[:3] != b"v10":
                continue
            plain = AESGCM(key).decrypt(data[3:15], data[15:], None).decode("utf-8", "replace")
        except Exception:
            continue
        m = _TOKEN_RE.search(plain)
        if m:
            tokens.append(m.group(1))
    return tokens


CLI_AUTH_FILES = ("Tencent-Cloud.coding-copilot.info", "workbuddy-desktop.info")


def _cli_tokens() -> list[str]:
    root = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "CodeBuddyExtension" / "Data" / "Public" / "auth"
    out = []
    for name in CLI_AUTH_FILES:
        try:
            auth = json.loads((root / name).read_text(encoding="utf-8")).get("auth") or {}
        except (OSError, ValueError):
            continue
        tok, exp_ms = auth.get("accessToken"), auth.get("expiresAt")
        if tok and (not exp_ms or float(exp_ms) / 1000 > time.time() + 60):
            out.append(tok)
    return out


def access_token() -> str | None:
    """A non-expired CodeBuddy access token, or None."""
    env = os.getenv("CODEBUDDY_ACCESS_TOKEN", "").strip()
    if env:
        return env
    cli = _cli_tokens()
    if cli:
        return cli[0]
    if os.name != "nt":
        return None
    now = time.time()
    for host in _host_dirs():
        try:
            for tok in _tokens_from_host(host):
                exp = _jwt_exp(tok)
                if exp is None or exp > now + 60:
                    return tok
        except Exception:
            continue
    return None


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def summarize(accounts: list[dict]) -> dict:
    """Totals the way the extension shows them: per package the current-cycle numbers when present,
    and the total only over packages that still have credits left."""
    remain = total = 0.0
    packages = []
    for a in accounts:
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


def fetch(timeout: float = 10.0) -> dict | None:
    """{remain, total, packages[]} for the signed-in CodeBuddy account, or None without a token."""
    import httpx

    token = access_token()
    if not token:
        return None
    body = {"PageNumber": 1, "PageSize": 200, "ProductCode": "p_tcaca", "Status": [0, 3],
            "OnlyValidPeriod": True, "PackageCodes": PACKAGE_CODES, "NeedInUsage": True}
    headers = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/153.0.0.0 Safari/537.36", "authorization": f"Bearer {token}", "accept": "application/json, text/plain, */*",
               "content-type": "application/json", "origin": API_BASE,
               "referer": f"{API_BASE}/profile/plans-usage", "x-client-platform": "web"}
    r = httpx.post(f"{API_BASE}/billing/meter/get-user-resource", json=body, headers=headers, timeout=timeout)
    r.raise_for_status()
    accounts = (((r.json() or {}).get("data") or {}).get("Response") or {}).get("Data", {}).get("Accounts") or []
    return summarize(accounts)



def _pct_used(left: float, size: float) -> float:
    return max(0.0, min(100.0, 100.0 * (1 - left / size))) if size > 0 else (0.0 if left > 0 else 100.0)


def _day(text: str) -> str:
    return str(text or "")[:10]


def package_label(pkg: dict) -> str:
    """"Trial 20.50/100 · until 2026-12-31": readable as is in Hermex's Usage screen and /usage, and parsed by
    the codebuddy-usage Desktop chip."""
    until = _day(pkg.get("expires"))
    return f"{pkg['name']} {pkg['left']:.2f}/{pkg['size']:g}" + (f" · until {until}" if until else "")


def windows_for(summary: dict, rows: list[tuple[str, float, float, str]]) -> list:
    """Window "Credits <remain>/<total>" (scope account: the whole balance), then the given rows (scope model:
    Hermes accepts only account or model, and model never marks the account exhausted)."""
    from agent.account_usage import AccountUsageWindow

    remain, total = summary["remain"], summary["total"]
    windows = [AccountUsageWindow(label=f"Credits {remain:.2f}/{total:g}", used_percent=_pct_used(remain, total))]
    for label, left, size, _ in rows:
        windows.append(AccountUsageWindow(label=label, used_percent=_pct_used(left, size), scope="model"))
    return windows


def _snapshot(provider: str, **fields):
    from datetime import datetime, timezone

    from agent.account_usage import AccountUsageSnapshot

    return AccountUsageSnapshot(provider=provider, source="workbuddy_billing", fetched_at=datetime.now(timezone.utc),
                                **fields)


def usage_snapshot(provider: str, enabled: bool = True, summary: dict | None = None):
    """The signed-in account's credits as Hermes usage windows (model picker, /usage, Desktop chip, Hermex):
    the balance, then one row per package that still has credits."""
    if not enabled:
        return _snapshot(provider, unavailable_reason="Credits lookup is off (hermes-kit setting codebuddy_credits)")
    data = summary if summary is not None else fetch()
    if data is None:
        return _snapshot(provider, unavailable_reason="No CodeBuddy sign-in found (run `codebuddy` once to sign in, "
                                                      "or set CODEBUDDY_ACCESS_TOKEN)")
    rows = [(package_label(p), p["left"], p["size"], p.get("expires") or "") for p in data["packages"] if p["left"] > 0]
    return _snapshot(provider, title="CodeBuddy credits", windows=tuple(windows_for(data, rows)),
                     details=(f"{data['remain']:.2f} / {data['total']:g} credits left",))


def pool_snapshot(provider: str, accounts: list[dict]):
    """An account pool's credits (wb_pool GET /v2/credits): the pooled balance, then one row per account,
    "<account> <remain>/<total>"."""
    good = [a for a in accounts if "error" not in a]
    if not good:
        why = "; ".join(f"{a.get('name')}: {a.get('error')}" for a in accounts) or "no accounts"
        return _snapshot(provider, unavailable_reason=f"Pool credits unavailable ({why})")
    summary = {"remain": sum(a["remain"] for a in good), "total": sum(a["total"] for a in good)}
    rows = [(f"{a['name']} {a['remain']:.2f}/{a['total']:g}", a["remain"], a["total"], "") for a in good]
    details = [f"{summary['remain']:.2f} / {summary['total']:g} credits left on {len(good)} account(s)"]
    details += [f"{a.get('name')}: {a.get('error')}" for a in accounts if "error" in a]
    return _snapshot(provider, title="CodeBuddy credits (account pool)", windows=tuple(windows_for(summary, rows)),
                     details=tuple(details))
