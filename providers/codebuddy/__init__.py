"""CodeBuddy CLI as a Hermes model provider (ACP over stdio).

Hermes keeps the agent loop, its tools and its approvals; CodeBuddy only answers model turns.
Its own tools are switched off (``--tools ""``), so the model asks for Hermes tools through
Hermes' ``<tool_call>`` text bridge. Sign-in, quota and model access stay with the CodeBuddy CLI
(``codebuddy`` once, interactively, to log in). Linked into
``$HERMES_HOME/plugins/model-providers/codebuddy`` by hermes-kit's bootstrap.ps1.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from functools import partial
from threading import Lock, Timer
from typing import Any

from agent import acp_client as _acp
from agent.acp_client import ACPClient
from providers import register_provider
from providers.base import ProviderProfile

from .connection import CodeBuddyConnection

try:
    from . import cb_util
except ImportError:  # imported as a flat module (tests)
    import cb_util  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

_ARGS = ("--acp", "--tools", "", "--strict-mcp-config", "--no-session-persistence")
_ACP_IDLE_SECONDS = 300
_CONTINUE = "Continue the conversation from the latest user request or tool result."


@dataclass
class _Conversation:
    connection: CodeBuddyConnection
    session: dict[str, Any]
    identity: tuple[str, str, str, tuple[str, ...]]
    history: tuple[str, ...] = ()
    reply: str = ""

    def delta(self, identity, messages, history) -> str | None:
        start = len(self.history)
        if (self.identity != identity or not self.connection.alive or len(history) <= start + 1
                or history[:start] != self.history or history[start] != self.reply
                or messages[start].get("role") != "assistant"):
            return None
        if any(message.get("role") not in ("user", "tool") for message in messages[start + 1:]):
            return None
        additions = "\n\n".join(block for block in history[start + 1:] if block)
        return f"{additions}\n\n{_CONTINUE}" if additions else None


def _kit_setting(key: str, default: bool = True) -> bool:
    """A hermes-kit plugin setting (plugins.entries.hermes-kit.settings.<key>); default when unset."""
    try:
        from hermes_cli.config import load_config_readonly

        value = ((((load_config_readonly() or {}).get("plugins") or {}).get("entries") or {})
                 .get("hermes-kit") or {}).get("settings", {}).get(key, default)
    except Exception:
        return default
    return value if isinstance(value, bool) else default


class _AsyncCodeBuddy:
    """Async facade for Hermes' auxiliary path (ACPClient's create is synchronous)."""

    def __init__(self, sync_client: Any):
        import asyncio
        from types import SimpleNamespace

        async def create(**kwargs: Any) -> Any:
            return await asyncio.to_thread(sync_client.chat.completions.create, **kwargs)

        self._sync = sync_client
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sync, name)


class CodeBuddyClient(ACPClient):
    HERMES_ASYNC_CLIENT = _AsyncCodeBuddy
    default_command = "codebuddy"
    default_args = _ARGS
    command_env_vars = ("CODEBUDDY_COMMAND",)
    args_env_var = "CODEBUDDY_ACP_ARGS"
    marker_base_url = "acp://codebuddy"
    placeholder_model = "codebuddy"
    label = "CodeBuddy"
    missing_command_hint = "Install CodeBuddy Code (npm i -g @tencent-ai/codebuddy-code) or set CODEBUDDY_COMMAND."
    auth_required_hint = "Sign in once by running `codebuddy` in a terminal."

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        exe, lead = cb_util.resolve_launch(self._acp_command)
        if lead:  # npm shim -> node <script>; the --acp probe would run `node --help`, so vouch for it
            self._acp_command, self._acp_args = exe, lead + [a for a in self._acp_args if a not in lead]
            _acp._ACP_PROBE_CACHE[exe] = True
        self._turn_lock = Lock()
        self._idle_lock = Lock()
        self._idle: _Conversation | None = None
        self._idle_timer: Timer | None = None

    def _take_idle(self, expected: _Conversation | None = None) -> _Conversation | None:
        with self._idle_lock:
            if expected is not None and self._idle is not expected:
                return None
            idle, self._idle = self._idle, None
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            return idle

    def _expire(self, expected: _Conversation) -> None:
        if idle := self._take_idle(expected):
            idle.connection.close()

    def _retain(self, state: _Conversation) -> None:
        with self._idle_lock:
            self._idle = state
            self._idle_timer = Timer(_ACP_IDLE_SECONDS, self._expire, args=(state,))
            self._idle_timer.daemon = True
            self._idle_timer.start()

    def close(self) -> None:
        if idle := self._take_idle():
            idle.connection.close()
        super().close()

    def _create_chat_completion(self, *, reasoning_effort: str | None = None, model: str | None = None,
                                messages: list[dict[str, Any]] | None = None, timeout: Any = None,
                                tools: list[dict[str, Any]] | None = None, tool_choice: Any = None,
                                stream: bool = False, codebuddy_session_id: str | None = None, **_: Any) -> Any:
        requested = str(model or "").strip()
        if not requested or requested == self.placeholder_model:
            requested = cb_util.DEFAULT_MODEL
        effort = cb_util.normalize_effort(reasoning_effort) or cb_util.effort_from_reasoning_config(None)
        head = (*_acp._PROMPT_PREAMBLE, *_acp._render_tool_bridge_sections(tools, tool_choice))
        messages = messages or []
        seconds = _acp._effective_timeout(timeout)
        prompt = cb_util.build_prompt(messages, head)
        scoped = bool(codebuddy_session_id and messages and self._turn_lock.acquire(blocking=False))
        try:
            identity = (codebuddy_session_id, requested, effort, head) if scoped else None
            message = self._complete_turn(prompt, messages, identity, requested, effort, seconds, bool(tools))
        finally:
            if scoped:
                self._turn_lock.release()
        from types import SimpleNamespace

        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="tool_calls" if message.tool_calls else "stop")],
            usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0, total_tokens=0,
                                  prompt_tokens_details=SimpleNamespace(cached_tokens=0)),
            model=model or self.placeholder_model)
        return _acp._completion_to_stream_chunks(completion) if stream else completion

    def _complete_turn(self, prompt, messages, identity, model, effort, seconds, has_tools):
        from types import SimpleNamespace

        history = tuple(cb_util.render_transcript([message]) for message in messages) if identity else ()
        state = self._take_idle() if identity else None
        delta = state.delta(identity, messages, history) if state else None
        if state and delta is None:
            state.connection.close()
            state = None

        ended = False
        try:
            if identity:
                deadline = time.monotonic() + seconds
                if state is None:
                    state = self._open_conversation(identity, deadline)
                try:
                    text, reasoning, ended = self._send_prompt(
                        state.session, partial(state.connection.request, deadline=deadline),
                        delta if delta is not None else prompt,
                    )
                except (RuntimeError, OSError):
                    remaining = deadline - time.monotonic()
                    if delta is None or remaining <= 0 or self.is_closed:
                        raise
                    state.connection.close()
                    state = None
                    text, reasoning = self._run_prompt(prompt, remaining, model, effort)
            else:
                text, reasoning = self._run_prompt(prompt, seconds, model, effort)

            tool_calls, cleaned, problem, trimmed = self._parse_reply(text, has_tools)
            if problem:
                if state:
                    state.connection.close()
                    state = None
                logger.warning("CodeBuddy reply %s; asking once more. Reply began: %.300r", problem, text)
                text2, reasoning2 = self._run_prompt(cb_util.retry_prompt(prompt, text, problem), seconds, model, effort)
                if text2.strip():
                    reasoning = reasoning2 or reasoning
                    tool_calls, cleaned, problem2, _ = self._parse_reply(text2, has_tools)
                    if problem2:
                        logger.warning("CodeBuddy retry still %s. Reply began: %.300r", problem2, text2)
            if state and ended and not trimmed and (cleaned or tool_calls) and state.connection.alive:
                state.history = history
                state.reply = cb_util.render_transcript([{"role": "assistant", "content": cleaned, "tool_calls": tool_calls}])
                self._retain(state)
                state = None
            return SimpleNamespace(content=cleaned, tool_calls=tool_calls, reasoning=reasoning or None,
                                   reasoning_content=reasoning or None, reasoning_details=None)
        finally:
            if state:
                state.connection.close()

    @staticmethod
    def _parse_reply(raw: str, has_tools: bool):
        raw = cb_util.repair_tool_calls(raw)
        problem = cb_util.bridge_problem(raw, has_tools=has_tools)
        parsed = (cb_util.cut_fake_transcript(raw) or raw) if "<tool_call>" in raw or problem else raw
        calls, cleaned = _acp._extract_tool_calls_from_text(parsed)
        if has_tools and not calls and "<tool_call>" in parsed:
            problem = ("contained a <tool_call> block Hermes could not parse (it must hold one JSON object: "
                       '{"id": "...", "type": "function", "function": {"name": "...", "arguments": "<JSON string>"}})')
        elif calls:
            problem = None
        return calls, cleaned, problem, parsed != raw

    def _open_conversation(self, identity, deadline: float) -> _Conversation:
        _, model, effort, _ = identity
        connection = CodeBuddyConnection(self)
        try:
            session = connection.initialize(deadline)
            self._configure_session(session, partial(connection.request, deadline=deadline), model, effort)
        except BaseException:
            connection.close()
            raise
        return _Conversation(connection, session, identity)

    def _run_prompt(self, prompt_text: str, timeout_seconds: float, model: str, effort: str) -> tuple[str, str]:
        with self._session(timeout_seconds) as (session, request):
            self._configure_session(session, request, model, effort)
            text, reasoning, _ = self._send_prompt(session, request, prompt_text)
            return text, reasoning

    def _configure_session(self, session, request, requested: str, effort: str) -> None:
        cb_util.save_table(cb_util.efforts_table(session))  # keep the per-model effort lists current
        try:
            selection = _acp._model_selection_request(session, requested, placeholder=self.placeholder_model)
            if selection is not None:
                request(*selection)
            else:
                logger.warning("CodeBuddy does not offer model %r; using the session default.", requested)
        except (RuntimeError, OSError, TypeError, AttributeError) as exc:
            logger.warning("CodeBuddy model selection for %r failed: %s", requested, exc)
        chosen = cb_util.clamp_effort(effort, cb_util.model_effort_options(session, requested))
        if chosen:
            try:
                request("session/set_config_option", {"sessionId": session["sessionId"], "configId": "thought_level", "value": chosen})
            except (RuntimeError, OSError) as exc:
                logger.warning("CodeBuddy effort %r rejected: %s", chosen, exc)

    @staticmethod
    def _send_prompt(session, request, prompt_text: str) -> tuple[str, str, bool]:
        text: list[str] = []
        reasoning: list[str] = []
        result = request("session/prompt", {"sessionId": session["sessionId"], "prompt": [{"type": "text", "text": prompt_text}]},
                         text_parts=text, reasoning_parts=reasoning)
        ended = isinstance(result, dict) and result.get("stopReason") == "end_turn"
        return cb_util.dsml_to_tool_calls("".join(text)), "".join(reasoning), ended


class CodeBuddyProfile(ProviderProfile):
    def create_client(self, **client_kwargs: Any) -> Any:
        return CodeBuddyClient(**client_kwargs)

    def supported_reasoning_efforts(self, model: str | None) -> tuple[str, ...] | None:
        """The model's real CodeBuddy levels (cached from ACP session/new); full ladder when unknown."""
        entry = cb_util.load_table().get(str(model or "").strip())
        efforts = entry.get("efforts") if isinstance(entry, dict) else None
        return tuple(efforts) if efforts else cb_util.EFFORT_LADDER

    def fetch_account_usage(self, *, base_url: str | None = None, api_key: str | None = None):
        """CodeBuddy credits as usage windows (model picker, /usage, Desktop status bar).

        Window "Credits <remain>/<total>" (scope account) is the whole balance; one window per package that
        still has credits, label "pkg|<name>|<left>/<size>|<expires>" (scope package, so it never marks the
        account exhausted), for the codebuddy-usage Desktop chip. The wire carries only label/percent/reset."""
        from datetime import datetime, timezone

        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

        if not _kit_setting("codebuddy_credits"):
            return AccountUsageSnapshot(provider=self.name, source="workbuddy_billing",
                                        fetched_at=datetime.now(timezone.utc),
                                        unavailable_reason="Credits lookup is off (hermes-kit setting codebuddy_credits)")
        try:
            from . import cb_credits
        except ImportError:
            import cb_credits  # type: ignore[no-redef]
        data = cb_credits.fetch()
        if data is None:
            return AccountUsageSnapshot(provider=self.name, source="workbuddy_billing",
                                        fetched_at=datetime.now(timezone.utc),
                                        unavailable_reason="No CodeBuddy sign-in found (run `codebuddy` once to sign in, "
                                                           "or set CODEBUDDY_ACCESS_TOKEN)")
        remain, total = data["remain"], data["total"]
        used = 100.0 * (1 - remain / total) if total > 0 else 100.0
        windows = [AccountUsageWindow(label=f"Credits {remain:.2f}/{total:g}", used_percent=max(0.0, min(100.0, used)))]
        for p in data["packages"]:
            if p["left"] <= 0:
                continue
            pct = 100.0 * (1 - p["left"] / p["size"]) if p["size"] > 0 else 0.0
            windows.append(AccountUsageWindow(
                label=f"pkg|{p['name']}|{p['left']:.2f}/{p['size']:g}|{p['expires']}",
                used_percent=max(0.0, min(100.0, pct)), scope="package"))
        return AccountUsageSnapshot(provider=self.name, source="workbuddy_billing", title="CodeBuddy credits",
                                    fetched_at=datetime.now(timezone.utc), windows=tuple(windows),
                                    details=(f"{remain:.2f} / {total:g} credits left",))

    def build_api_kwargs_extras(self, *, reasoning_config: dict | None = None, session_id: str | None = None,
                                **context: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        extras = {"reasoning_effort": cb_util.effort_from_reasoning_config(reasoning_config)}
        if session_id:
            extras["codebuddy_session_id"] = session_id
        return {}, extras

    def fetch_models(self, *, api_key: str | None = None, base_url: str | None = None,
                     timeout: float = 15.0) -> list[str] | None:
        try:
            table = cb_util.efforts_table(cb_util.probe_session(max(timeout, 30.0)))
            cb_util.save_table(table)
            return list(table)
        except Exception as exc:  # discovery failure -> picker falls back to fallback_models
            logger.info("CodeBuddy model discovery failed: %s", exc)
            return None


codebuddy_profile = CodeBuddyProfile(
    name="codebuddy",
    aliases=("codebuddy-cli", "cbc"),
    display_name="CodeBuddy CLI",
    description="DeepSeek, GLM, Kimi, Hunyuan … on your CodeBuddy plan, through the signed-in CodeBuddy CLI (ACP)",
    signup_url="https://www.codebuddy.cn/cli",
    base_url="acp://codebuddy",
    api_mode="chat_completions",
    auth_type="external_process",
    process_command="codebuddy",
    process_args=_ARGS,
    process_command_env_vars=("CODEBUDDY_COMMAND",),
    process_args_env_var="CODEBUDDY_ACP_ARGS",
    default_aux_model="",
    fallback_models=(cb_util.DEFAULT_MODEL, "glm-5.3", "kimi-k3.1-pro", "hy4std"),
    supports_vision=False,
)

register_provider(codebuddy_profile)
