"""Keep Hermes' browser attached to the user's live Chrome (chrome://inspect/#remote-debugging mode).

That Chrome mode serves no /json/version and its ws://…/devtools/browser/<id> changes on every restart, so
a fixed ``browser.cdp_url`` goes stale. Before each browser tool call we read Chrome's DevToolsActivePort and,
when it changed, do what Hermes Desktop's own ``/browser connect`` does: reap this profile's browser sessions,
publish the live override, reap again. We only ever replace or clear an override WE set — an explicit
``/browser connect``/``disconnect`` by the user is left alone.

Built against Hermes Agent v0.23.5 internals (tools.browser_session_cdp, tools.browser_session_lifecycle).
Every failure is swallowed: a pre_tool_call hook that raises would block the tool call.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

BROWSER_TOOLS = {"browser_exec", "browser_cdp", "browser_dialog"}
# browser_cdp opens a fresh websocket per call (two with its target check), and the live Chrome asks
# "Allow remote debugging?" for every one. browser_exec's harness keeps one connection open.
BROWSER_CDP_BLOCK = {
    "action": "block",
    "message": ("browser_cdp is off while Hermes uses the user's live Chrome: every call opens a new "
                "connection and Chrome makes the user click Allow each time. Use browser_exec instead and "
                "call cdp('Domain.method', **params) inside it, e.g. cdp('Target.getTargets') or "
                "cdp('Runtime.evaluate', expression='document.title', returnByValue=True); it reuses one "
                "open connection."),
}
_PATH_RE = re.compile(r"^/devtools/browser/[A-Za-z0-9-]{1,64}$")
_lock = threading.Lock()
_owned: Optional[str] = None  # override this plugin published (None: we own nothing)


def port_file() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data" / "DevToolsActivePort"


def read_endpoint(path: Path) -> Optional[str]:
    """Loopback ws URL from a DevToolsActivePort file, or None when absent/malformed."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if len(lines) < 2 or not lines[0].strip().isdigit():
        return None
    port, ws_path = int(lines[0].strip()), lines[1].strip()
    if not (0 < port < 65536) or not _PATH_RE.match(ws_path):
        return None
    return f"ws://127.0.0.1:{port}{ws_path}"


def sync_with(want: Optional[str], get_live: Callable[[], str], set_live: Callable[[Optional[str]], None],
              reap: Callable[[], None]) -> None:
    global _owned
    with _lock:
        live = get_live() or ""
        if live and live != _owned:
            return  # the user connected somewhere explicitly
        if not live and _owned is not None:
            if want == _owned:
                return  # the user disconnected; don't reattach to the same Chrome session
            _owned = None  # Chrome restarted since: start fresh below
        if (want or "") == live:
            return
        reap()
        set_live(want or None)
        reap()
        _owned = want or None
        logger.info("hermes-kit: browser CDP %s", "-> live Chrome" if want else "cleared (Chrome debugging off)")


def sync(enabled: bool = True) -> None:
    """``enabled=False`` (plugin setting live_chrome off) releases an override we set and attaches nothing."""
    try:
        from hermes_constants import hermes_home_key
        from tools.browser_session_cdp import live_cdp_override, set_live_cdp_override
        from tools.browser_session_lifecycle import cleanup_profile_browsers
    except Exception:  # not inside Hermes (tests) or internals moved
        return
    try:
        sync_with(read_endpoint(port_file()) if enabled else None, live_cdp_override, set_live_cdp_override,
                  lambda: cleanup_profile_browsers(hermes_home_key()))
    except Exception as exc:
        logger.warning("hermes-kit: Chrome CDP sync failed: %s", exc)
