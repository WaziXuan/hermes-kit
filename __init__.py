"""hermes-kit: Hermes guard rails, model providers and live-Chrome attach (see README.md).

Settings (plugin.yaml ``config_schema``, Desktop -> Plugins -> hermes-kit, stored under
``plugins.entries.hermes-kit.settings``) are read on every tool call, so a change applies
without restarting the gateway.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _setting(ctx, key: str, default: bool = True) -> bool:
    try:
        value = ctx.get_config(key, default)
    except Exception:
        return default
    return value if isinstance(value, bool) else default


def register(ctx):
    from . import browser_cursor, chrome_cdp, guard

    def pre_tool_call(*, tool_name=None, args=None, task_id=None, **_):
        if tool_name in chrome_cdp.BROWSER_TOOLS:
            live = _setting(ctx, "live_chrome", False)
            chrome_cdp.sync(enabled=live)  # never raises
            if live and tool_name == "browser_cdp":
                return chrome_cdp.BROWSER_CDP_BLOCK  # each call is a new connection = a new Chrome prompt
            if tool_name == "browser_exec":
                browser_cursor.ensure(task_id, enabled=_setting(ctx, "agent_cursor", True))  # never raises
            return None
        try:
            off = frozenset(kind for key, kind in guard.SETTING_KINDS.items() if not _setting(ctx, key))
            return guard.decide(tool_name, args, off)
        except Exception as exc:  # fail closed, with a readable reason
            logger.exception("hermes-kit guard failed")
            return {"action": "block", "message": f"hermes-kit guard error: {exc}"}

    ctx.register_hook("pre_tool_call", pre_tool_call)
    # delegation.backend "pick-model": a subagent may run on a model the user names
    if hasattr(ctx, "register_delegation_provider"):
        try:
            from . import delegation_backend
            ctx.register_delegation_provider(
                delegation_backend.make_provider(lambda: _setting(ctx, "subagent_models")))
        except Exception:
            logger.exception("hermes-kit: delegation backend not registered")
    # /btw in a turn that is still running: keep the finished tool rounds instead of an empty snapshot
    try:
        from . import btw_snapshot
        btw_snapshot.install()
    except Exception:
        logger.exception("hermes-kit: /btw snapshot fix not installed")
    # Attach once at load too, so tools gated on a configured CDP endpoint (browser_cdp) are offered
    # from the first turn instead of only after the first browser call.
    chrome_cdp.sync(enabled=_setting(ctx, "live_chrome", False))
