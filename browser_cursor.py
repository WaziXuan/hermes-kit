"""Show the agent's mouse in the page, like Codex's browser: a labelled cursor glides to each point
Hermes clicks, scrolls or hovers, and a ripple marks the click.

How it gets in: every ``browser_exec`` call runs ``python -m browser_harness.run`` in a fresh
interpreter, and the harness loads ``agent_helpers.py`` from the task's workspace into its helpers
module (public names override the harness's own). Before each ``browser_exec`` the gateway side
(:func:`ensure`) keeps a small marked block in that file which loads this module by path; the
harness side (:func:`install`) wraps ``cdp()``, which every mouse event goes through
(``click_at_xy``, ``scroll``, and raw ``cdp("Input.dispatchMouseEvent", ...)`` from the agent).

The cursor is drawn in a closed shadow root with ``pointer-events: none`` (Chrome's hit-testing
skips it, so clicks land where they would without it), built with DOM and Web Animations calls only
(no inline <style>, no innerHTML: strict CSP and Trusted Types pages still get it), and hidden while
the harness takes a screenshot so the model never sees it. Any failure is swallowed: the cursor is
cosmetic and must never cost a click.

The harness side imports nothing from Hermes; it runs inside the harness interpreter.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional

MARK_START = "# >>> hermes-kit agent cursor"
MARK_END = "# <<< hermes-kit agent cursor"
_BLOCK_RE = re.compile(re.escape(MARK_START) + r".*?" + re.escape(MARK_END) + r"\n?", re.S)
_POS_FILE = ".hermes-cursor.json"
_DEFAULT_MS = 450

# ---------------------------------------------------------------- gateway side (Hermes process)


def stub(module_path: str) -> str:
    """The block kept in a workspace's agent_helpers.py: load this file by path, wrap ``cdp``."""
    return (
        f"{MARK_START} (added by the hermes-kit plugin, setting \"Show the agent's cursor\")\n"
        "def _hermes_kit_cursor():\n"
        "    import importlib.util, sys\n"
        f"    spec = importlib.util.spec_from_file_location('hermes_kit_browser_cursor', {module_path!r})\n"
        "    mod = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(mod)\n"
        "    return mod.install(sys.modules['browser_harness.helpers'])\n"
        "try:\n"
        "    cdp = _hermes_kit_cursor()\n"
        "except Exception:\n"
        "    pass\n"
        f"{MARK_END}\n"
    )


def ensure_in(workspace: Path, enabled: bool, module_path: Optional[str] = None) -> None:
    """Add (enabled) or remove (not enabled) our block in ``workspace/agent_helpers.py``, leaving
    whatever the agent wrote there alone. Rewrites only when the block is missing or stale."""
    path = Path(workspace) / "agent_helpers.py"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    rest = _BLOCK_RE.sub("", text)
    rest = rest.rstrip("\n") + "\n" if rest.strip() else ""
    if enabled:
        want = stub(module_path or str(Path(__file__).resolve()))
        new = rest + "\n" + want if rest else want
    else:
        new = rest
    if new == text:
        return
    if not new:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new, encoding="utf-8")


def ensure(task_id: Optional[str], enabled: bool) -> None:
    """Before a ``browser_exec``: keep the task workspace's cursor block in step with the setting.
    Never raises (a pre_tool_call hook that raises would block the call)."""
    try:
        from tools.browser_use_cli import _workspace_dir
    except Exception:  # not inside Hermes (tests) or internals moved
        return
    try:
        workspace = _workspace_dir(task_id)
        if workspace:
            ensure_in(Path(workspace), enabled)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("hermes-kit: agent cursor setup failed", exc_info=True)


# ---------------------------------------------------------------- harness side (browser_exec process)

# One expression, called with a JSON argument: {op, x, y, ms, start}. op: move | press | hide | show.
_JS = r"""
(async (a) => {
  const W = window;
  let s = W.__hermesKitCursor;
  if (a.op === 'hide' || a.op === 'show') {
    if (s && s.host.isConnected) s.host.style.visibility = a.op === 'hide' ? 'hidden' : '';
    return null;
  }
  if (!s || !s.host.isConnected) {
    const NS = 'http://www.w3.org/2000/svg';
    const host = document.createElement('div');
    host.setAttribute('data-hermes-cursor', '');
    Object.assign(host.style, {position: 'fixed', left: '0', top: '0', width: '0', height: '0',
      overflow: 'visible', zIndex: '2147483647', pointerEvents: 'none'});
    const root = host.attachShadow({mode: 'closed'});
    const cur = document.createElement('div');
    Object.assign(cur.style, {position: 'absolute', left: '0', top: '0', width: '0', height: '0',
      pointerEvents: 'none', willChange: 'transform'});
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('width', '24'); svg.setAttribute('height', '28'); svg.setAttribute('viewBox', '0 0 24 28');
    Object.assign(svg.style, {position: 'absolute', left: '-3px', top: '-2px', overflow: 'visible',
      transformOrigin: '3px 2px', filter: 'drop-shadow(0 2px 3px rgba(0,0,0,.35))'});
    const p = document.createElementNS(NS, 'path');
    p.setAttribute('d', 'M3 2 L3 22.5 L8.4 17.6 L12.2 26 L15.9 24.4 L12.2 16.2 L19.5 16.2 Z');
    p.setAttribute('fill', '#111827'); p.setAttribute('stroke', '#ffffff');
    p.setAttribute('stroke-width', '1.6'); p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    const tag = document.createElement('div');
    tag.textContent = 'Hermes';
    Object.assign(tag.style, {position: 'absolute', left: '15px', top: '21px', padding: '2px 7px',
      borderRadius: '9px', background: '#7c3aed', color: '#fff', whiteSpace: 'nowrap',
      font: '600 11px/1.3 system-ui, -apple-system, "Segoe UI", sans-serif', letterSpacing: '.2px',
      boxShadow: '0 1px 3px rgba(0,0,0,.3)'});
    cur.append(svg, tag);
    root.appendChild(cur);
    (document.documentElement || document.body).appendChild(host);
    const st = a.start || [W.innerWidth / 2, W.innerHeight / 2];
    s = W.__hermesKitCursor = {host, root, cur, svg, x: st[0], y: st[1]};
    cur.style.transform = `translate(${s.x}px,${s.y}px)`;
  }
  s.host.style.visibility = '';
  const fx = s.x, fy = s.y, tx = a.x, ty = a.y;
  const dist = Math.hypot(tx - fx, ty - fy);
  const to = `translate(${tx}px,${ty}px)`;
  if (dist > 1 && a.ms > 0 && !document.hidden) {
    const dur = Math.min(a.ms, Math.max(140, dist * 0.9));
    const anim = s.cur.animate([{transform: `translate(${fx}px,${fy}px)`}, {transform: to}],
      {duration: dur, easing: 'cubic-bezier(.35,.75,.25,1)'});
    s.cur.style.transform = to;
    await Promise.race([anim.finished.catch(() => {}), new Promise(r => setTimeout(r, dur + 120))]);
  } else {
    s.cur.style.transform = to;
  }
  s.x = tx; s.y = ty;
  if (a.op === 'press' && !document.hidden) {
    const r = document.createElement('div');
    Object.assign(r.style, {position: 'absolute', left: (tx - 14) + 'px', top: (ty - 14) + 'px',
      width: '28px', height: '28px', borderRadius: '50%', boxSizing: 'border-box',
      border: '2px solid #7c3aed', background: 'rgba(124,58,237,.22)', pointerEvents: 'none'});
    s.root.insertBefore(r, s.cur);
    r.animate([{transform: 'scale(.3)', opacity: 1}, {transform: 'scale(1.7)', opacity: 0}],
      {duration: 520, easing: 'ease-out'}).finished.then(() => r.remove(), () => r.remove());
    s.svg.animate([{transform: 'scale(1)'}, {transform: 'scale(.82)'}, {transform: 'scale(1)'}],
      {duration: 220, easing: 'ease-out'});
  }
  return [s.x, s.y];
})(__ARG__)
"""


def _duration_ms() -> int:
    try:
        return max(0, min(2000, int(os.environ.get("HERMES_KIT_CURSOR_MS", _DEFAULT_MS))))
    except ValueError:
        return _DEFAULT_MS


def _pos_path() -> Optional[Path]:
    ws = os.environ.get("BH_AGENT_WORKSPACE")
    return Path(ws) / _POS_FILE if ws else None


def _load_pos() -> Optional[list]:
    p = _pos_path()
    try:
        v = json.loads(p.read_text(encoding="utf-8")) if p else None
    except (OSError, ValueError):
        return None
    return v if isinstance(v, list) and len(v) == 2 and all(isinstance(n, (int, float)) for n in v) else None


def _save_pos(pos: Any) -> None:
    p = _pos_path()
    if p and isinstance(pos, list) and len(pos) == 2:
        try:
            p.write_text(json.dumps(pos), encoding="utf-8")
        except OSError:
            pass


def make_wrapper(orig: Callable[..., Any], ms: Optional[int] = None) -> Callable[..., Any]:
    """``orig`` (the harness ``cdp``) with the cursor drawn before mouse events and hidden around
    screenshots. Same signature: ``cdp(method, session_id=None, _response_timeout=..., **params)``."""
    if getattr(orig, "_hermes_kit_cursor", False):
        return orig
    duration = _duration_ms() if ms is None else ms

    def overlay(session_id: Any, arg: dict) -> Any:
        res = orig("Runtime.evaluate", session_id=session_id, expression=_JS.replace("__ARG__", json.dumps(arg)),
                   awaitPromise=True, returnByValue=True)
        return ((res or {}).get("result") or {}).get("value")

    def cdp(method, *args, **kwargs):
        sid = kwargs.get("session_id", args[0] if args else None)
        hidden = False
        try:
            if method == "Input.dispatchMouseEvent":
                kind = kwargs.get("type")
                x, y = kwargs.get("x"), kwargs.get("y")
                if kind in ("mousePressed", "mouseMoved", "mouseWheel") and isinstance(x, (int, float)) \
                        and isinstance(y, (int, float)):
                    op = "press" if kind == "mousePressed" else "move"
                    ms_ = duration if kind != "mouseWheel" else min(duration, 250)
                    _save_pos(overlay(sid, {"op": op, "x": x, "y": y, "ms": ms_, "start": _load_pos()}))
            elif method == "Page.captureScreenshot":
                overlay(sid, {"op": "hide"})
                hidden = True
        except Exception:
            pass
        try:
            return orig(method, *args, **kwargs)
        finally:
            if hidden:
                try:
                    overlay(sid, {"op": "show"})
                except Exception:
                    pass

    cdp._hermes_kit_cursor = True  # type: ignore[attr-defined]
    cdp.__wrapped__ = orig  # type: ignore[attr-defined]
    cdp.__doc__ = getattr(orig, "__doc__", None)
    return cdp


def install(helpers: Any) -> Callable[..., Any]:
    """Called from the workspace stub while ``browser_harness.helpers`` is still importing; returns
    the wrapped ``cdp`` that the harness then copies over its own (agent_helpers names win)."""
    return make_wrapper(helpers.cdp)
