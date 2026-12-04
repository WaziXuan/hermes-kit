"""WorkBuddy account pool as a Hermes model provider.

Plain OpenAI chat/completions against the WorkBuddy gateway, so tool calls are native (no text bridge,
no CLI process per turn). Each account is one API key in Hermes' credential pool
(``hermes auth add workbuddy --type api-key --label <name>``); the pool picks a key per request and, with
``classify_api_error`` below, benches a key whose credits ran out (14018) or that is rate limited (6004)
and retries on the next one. Linked into ``$HERMES_HOME/plugins/model-providers/workbuddy`` by bootstrap.ps1. The key can also be set in
Desktop -> Plugins -> hermes-kit ("WorkBuddy key", stored in .env as WORKBUDDY_API_KEY), next to the pool URL.
"""
from __future__ import annotations

import logging
from typing import Any

from providers import register_provider
from providers.base import ProviderProfile

logger = logging.getLogger(__name__)
_last_refresh = 0.0  # last background catalog refresh attempt

try:
    from . import wb_util
except ImportError:  # imported as a flat module (tests)
    import wb_util  # type: ignore[no-redef]


def _pool_url() -> str:
    """hermes-kit setting ``workbuddy_pool_url`` (Desktop -> Plugins -> hermes-kit): your own account pool
    (pool/wb_pool.py). Empty = the gateway itself, with the keys in Hermes' credential pool."""
    try:
        from hermes_cli.config import load_config_readonly

        value = ((((load_config_readonly() or {}).get("plugins") or {}).get("entries") or {})
                 .get("hermes-kit") or {}).get("settings", {}).get("workbuddy_pool_url")
    except Exception:
        return ""
    return str(value).strip().rstrip("/") if isinstance(value, str) else ""


def _kit_flag(key: str, default: bool = True) -> bool:
    try:
        from hermes_cli.config import load_config_readonly

        value = ((((load_config_readonly() or {}).get("plugins") or {}).get("entries") or {})
                 .get("hermes-kit") or {}).get("settings", {}).get(key, default)
    except Exception:
        return default
    return value if isinstance(value, bool) else default


def _cb_credits():
    """The CodeBuddy provider's cb_credits.py. Hermes runs each provider from its own copy, so look next to this
    folder first (a checkout, tests), then in the linked model-providers/codebuddy and the hermes-kit plugin."""
    import importlib.util
    from pathlib import Path

    candidates = [Path(__file__).resolve().parent.parent / "codebuddy"]
    try:
        from hermes_constants import get_hermes_home

        home = Path(get_hermes_home())
        candidates += [home / "plugins" / "model-providers" / "codebuddy",
                       home / "plugins" / "hermes-kit" / "providers" / "codebuddy"]
    except Exception:
        pass
    for folder in candidates:
        path = folder / "cb_credits.py"
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("hermes_kit_cb_credits", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        except Exception as exc:
            logger.debug("workbuddy: could not load %s: %s", path, exc)
    return None


class _AsyncWorkBuddy:
    """Async facade for Hermes' auxiliary path, over the sync client (keeps the streaming fix below)."""

    def __init__(self, sync_client: Any):
        import asyncio
        from types import SimpleNamespace

        async def create(**kwargs: Any) -> Any:
            if kwargs.get("stream"):  # an async caller wants an async iterator
                chunks = await asyncio.to_thread(lambda: list(sync_client.chat.completions.create(**kwargs)))

                async def gen():
                    for c in chunks:
                        yield c
                return gen()
            return await asyncio.to_thread(sync_client.chat.completions.create, **kwargs)

        self._sync = sync_client
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sync, name)


def _client_class():
    from openai import OpenAI

    class WorkBuddyOpenAI(OpenAI):
        """OpenAI client that never sends a non-streaming request (the gateway answers those with 11101):
        stream=False is sent as a stream and assembled into one completion."""
        HERMES_ASYNC_CLIENT = _AsyncWorkBuddy

        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__(*args, **kwargs)
            completions = self.chat.completions
            original = completions.create

            def create(*a: Any, **kw: Any) -> Any:
                if kw.get("stream"):
                    return original(*a, **kw)
                kw = {**kw, "stream": True, "stream_options": {**(kw.get("stream_options") or {}), "include_usage": True}}
                return wb_util.assemble(original(*a, **kw))

            completions.create = create

    return WorkBuddyOpenAI


class WorkBuddyProfile(ProviderProfile):
    def create_client(self, **client_kwargs: Any) -> Any:
        """OpenAI client plus this key's account headers (X-User-Id from the token's ``sub``), so each pooled
        key is sent as its own account; non-streaming calls go out as streams."""
        OpenAI = _client_class()

        kwargs = dict(client_kwargs)
        pool = _pool_url()
        if pool:  # read per client, so a change in Settings applies to the next request
            kwargs["base_url"] = pool
        headers = dict(kwargs.pop("default_headers", None) or {})
        headers.update(wb_util.account_headers(str(kwargs.get("api_key") or "")))
        if "http_client" not in kwargs:
            try:
                from agent.process_bootstrap import build_keepalive_http_client
                http = build_keepalive_http_client(str(kwargs.get("base_url") or ""))
                if http is not None:
                    kwargs["http_client"] = http
            except Exception:
                pass
        kwargs.setdefault("max_retries", 0)  # Hermes' loop retries and rotates keys
        global _last_refresh
        import time
        if wb_util.models_stale() and time.time() - _last_refresh > 600:  # fresh catalog, never blocking a request
            import threading
            _last_refresh = time.time()
            threading.Thread(target=_refresh_catalog, args=(kwargs.get("api_key"), kwargs.get("base_url")),
                             daemon=True, name="workbuddy-catalog").start()
        allowed = {"api_key", "base_url", "timeout", "max_retries", "http_client", "default_query", "organization",
                   "project", "websocket_base_url"}
        return OpenAI(default_headers=headers, **{k: v for k, v in kwargs.items() if k in allowed})

    def prepare_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return wb_util.guard_messages(messages)

    def build_api_kwargs_extras(self, *, reasoning_config: dict | None = None, model: str | None = None,
                                **context: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if reasoning_config is None:
            # nothing asked: auxiliary tasks carry their effort in extra_body.reasoning (the pool maps it),
            # the main loop always passes a config
            return {}, {}
        entry = wb_util.load_models().get(str(model or "").strip()) or {}
        effort = wb_util.effort_for(reasoning_config, entry.get("efforts"))
        return {}, ({"reasoning_effort": effort} if effort else {})

    def supported_reasoning_efforts(self, model: str | None) -> tuple[str, ...] | None:
        entry = wb_util.load_models().get(str(model or "").strip())
        efforts = entry.get("efforts") if isinstance(entry, dict) else None
        return tuple(efforts) if efforts else wb_util.EFFORT_LADDER

    def get_model_context_length(self, model: str) -> int | None:
        """The plan's window for *model* from the pool's catalog (WorkBuddy's own product config), so
        compaction runs at the real limit instead of a guess; a user's model.context_length still wins."""
        entry = wb_util.load_models().get(str(model or "").strip())
        value = entry.get("context_length") if isinstance(entry, dict) else None
        return value if type(value) is int and value > 0 else None

    def fetch_account_usage(self, *, base_url: str | None = None, api_key: str | None = None):
        """CodeBuddy credits (same plan). With a pool URL: every pool account's balance (the accounts this
        provider actually spends); otherwise this machine's CodeBuddy sign-in."""
        credits = _cb_credits()
        if credits is None:
            return None
        enabled = _kit_flag("codebuddy_credits")
        pool = _pool_url()
        if not (enabled and pool):
            return credits.usage_snapshot(self.name, enabled)
        accounts = _pool_credits(pool, api_key or _pool_key())
        if accounts is None:
            return credits.pool_snapshot(self.name, [{"name": "pool", "error": "unreachable or key rejected"}])
        return credits.pool_snapshot(self.name, accounts)

    def fetch_models(self, *, api_key: str | None = None, base_url: str | None = None,
                     timeout: float = 15.0) -> list[str] | None:
        _refresh_catalog(api_key, base_url, timeout)
        return list(wb_util.load_models()) or list(wb_util.FALLBACK_MODELS)


def _pool_key() -> str:
    """The key for the pool: WORKBUDDY_API_KEY, else the first workbuddy entry of Hermes' credential pool."""
    import os

    key = os.getenv("WORKBUDDY_API_KEY", "").strip()
    if key:
        return key
    try:
        from agent.credential_pool import load_pool

        for entry in load_pool("workbuddy").entries():
            key = str(getattr(entry, "runtime_api_key", "") or "").strip()
            if key:
                return key
    except Exception as exc:
        logger.debug("workbuddy: no pool key: %s", exc)
    return ""


def _pool_credits(pool: str, key: str, timeout: float = 20.0) -> list[dict] | None:
    """wb_pool GET /v2/credits -> [{name, remain, total, packages} | {name, error}], or None."""
    if not key:
        return None
    import json
    import urllib.request
    try:
        req = urllib.request.Request(pool.rstrip("/") + "/credits", headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            accounts = json.loads(resp.read().decode("utf-8")).get("accounts")
        return accounts if isinstance(accounts, list) else None
    except Exception as exc:
        logger.debug("workbuddy: pool credits from %s failed: %s", pool, exc)
        return None


def _refresh_catalog(api_key: str | None, base_url: str | None, timeout: float = 15.0) -> bool:
    """Ask the pool for the plan's catalog (models, effort levels, image support, credit rates) and cache it.
    Only a pool answers with a catalog; the gateway itself or a plain list leaves the cache as it was."""
    url = (_pool_url() or str(base_url or "")).rstrip("/")
    if not url or url.startswith(wb_util.DIRECT_URL) or not api_key:
        return False
    import json
    import urllib.request
    try:
        req = urllib.request.Request(url + "/models", headers={"Authorization": f"Bearer {api_key}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            table = wb_util.catalog_table(json.loads(resp.read().decode("utf-8")))
        saved = wb_util.save_models(table)
        if table:
            wb_util.write_rates_plugin(table)  # credit-rate badges in Desktop's model picker
        return saved
    except Exception as exc:  # offline pool: keep the cached catalog
        logger.debug("workbuddy: catalog refresh from %s failed: %s", url, exc)
        return False


def _classify(error: Any = None, *, status_code: int | None = None, error_code: Any = None, message: Any = "",
              body: Any = None, model: Any = None, **_: Any) -> dict | None:
    return wb_util.classify(status_code, body, message or (str(error) if error else ""))


workbuddy_profile = WorkBuddyProfile(
    name="workbuddy",
    aliases=("wb", "workbuddy-pool"),
    display_name="WorkBuddy (account pool)",
    description="DeepSeek, GLM, Kimi, Hunyuan … on your WorkBuddy/CodeBuddy plan over HTTP; one API key per account, "
                "rotated on rate limits and used-up credits",
    signup_url="https://www.codebuddy.cn/",
    env_vars=("WORKBUDDY_API_KEY",),
    base_url=wb_util.BASE_URL,
    api_mode="chat_completions",
    auth_type="api_key",
    supports_health_check=False,
    supports_streaming=True,
    default_aux_model="",
    fallback_models=wb_util.FALLBACK_MODELS,
    supports_vision=True,  # DeepSeek V4.1 Flash, Hy4, GLM-5.3 Flash read images (tested)
    classify_api_error=_classify,
)

register_provider(workbuddy_profile)
