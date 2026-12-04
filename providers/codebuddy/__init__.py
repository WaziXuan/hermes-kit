"""CodeBuddy CLI as a Hermes model provider (ACP over stdio).

Hermes keeps the agent loop, its tools and its approvals; CodeBuddy only answers model turns.
Its own tools are switched off (``--tools ""``), so the model asks for Hermes tools through
Hermes' ``<tool_call>`` text bridge. Sign-in, quota and model access stay with the CodeBuddy CLI
(``codebuddy`` once, interactively, to log in). Linked into
``$HERMES_HOME/plugins/model-providers/codebuddy`` by hermes-kit's bootstrap.ps1.
"""
from __future__ import annotations

import logging
from typing import Any

from agent import acp_client as _acp
from agent.acp_client import ACPClient
from providers import register_provider
from providers.base import ProviderProfile

try:
    from . import cb_util
except ImportError:  # imported as a flat module (tests)
    import cb_util  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

_ARGS = ("--acp", "--tools", "", "--strict-mcp-config", "--no-session-persistence")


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
        self._turn_effort: str | None = None

    def _create_chat_completion(self, *, reasoning_effort: str | None = None, model: str | None = None,
                                messages: list[dict[str, Any]] | None = None, timeout: Any = None,
                                tools: list[dict[str, Any]] | None = None, tool_choice: Any = None,
                                stream: bool = False, **_: Any) -> Any:
        """ACPClient's turn, with this provider's transcript (own tool calls + tagged results, see
        cb_util.build_prompt) and one retry when the reply breaks the tool-call bridge."""
        from types import SimpleNamespace

        self._turn_effort = cb_util.normalize_effort(reasoning_effort) or cb_util.effort_from_reasoning_config(None)
        head = [*_acp._PROMPT_PREAMBLE, *_acp._render_tool_bridge_sections(tools, tool_choice)]
        prompt = cb_util.build_prompt(messages or [], head)
        seconds = _acp._effective_timeout(timeout)
        def parse(raw: str):
            raw = cb_util.repair_tool_calls(raw)
            problem = cb_util.bridge_problem(raw, has_tools=bool(tools))
            if "<tool_call>" in raw or problem:
                raw = cb_util.cut_fake_transcript(raw) or raw
            calls, cleaned_text = _acp._extract_tool_calls_from_text(raw)
            if tools and not calls and "<tool_call>" in raw:
                problem = ("contained a <tool_call> block Hermes could not parse (it must hold one JSON object: "
                           '{"id": "...", "type": "function", "function": {"name": "...", "arguments": "<JSON string>"}})')
            elif calls:
                problem = None
            return calls, cleaned_text, problem

        text, reasoning = self._run_prompt(prompt, timeout_seconds=seconds, model=model)
        tool_calls, cleaned, problem = parse(text)
        if problem:
            logger.warning("CodeBuddy reply %s; asking once more. Reply began: %.300r", problem, text)
            text2, reasoning2 = self._run_prompt(cb_util.retry_prompt(prompt, text, problem),
                                                 timeout_seconds=seconds, model=model)
            if text2.strip():
                reasoning = reasoning2 or reasoning
                tool_calls, cleaned, problem2 = parse(text2)
                if problem2:
                    logger.warning("CodeBuddy retry still %s. Reply began: %.300r", problem2, text2)
        message = SimpleNamespace(content=cleaned, tool_calls=tool_calls, reasoning=reasoning or None,
                                  reasoning_content=reasoning or None, reasoning_details=None)
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="tool_calls" if tool_calls else "stop")],
            usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0, total_tokens=0,
                                  prompt_tokens_details=SimpleNamespace(cached_tokens=0)),
            model=model or self.placeholder_model)
        return _acp._completion_to_stream_chunks(completion) if stream else completion

    def _run_prompt(self, prompt_text: str, *, timeout_seconds: float, model: str | None = None) -> tuple[str, str]:
        requested = str(model or "").strip()
        if not requested or requested == self.placeholder_model:
            requested = cb_util.DEFAULT_MODEL
        with self._session(timeout_seconds) as (session, request):
            sid = str(session.get("sessionId") or "").strip()
            cb_util.save_table(cb_util.efforts_table(session))  # keep the per-model effort lists current
            try:
                selection = _acp._model_selection_request(session, requested, placeholder=self.placeholder_model)
                if selection is not None:
                    request(*selection)
                else:
                    logger.warning("CodeBuddy does not offer model %r; using the session default.", requested)
            except (RuntimeError, TimeoutError, OSError, TypeError, AttributeError) as exc:
                logger.warning("CodeBuddy model selection for %r failed: %s", requested, exc)
            effort = cb_util.clamp_effort(self._turn_effort or cb_util.DEFAULT_EFFORT,
                                          cb_util.model_effort_options(session, requested))
            if effort:
                try:
                    request("session/set_config_option", {"sessionId": sid, "configId": "thought_level", "value": effort})
                except (RuntimeError, TimeoutError, OSError) as exc:
                    logger.warning("CodeBuddy effort %r rejected: %s", effort, exc)
            text: list[str] = []
            reasoning: list[str] = []
            request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": prompt_text}]},
                    text_parts=text, reasoning_parts=reasoning)
            # DeepSeek may answer in its native DSML tool-call markup; turn it into Hermes' <tool_call> bridge
            return cb_util.dsml_to_tool_calls("".join(text)), "".join(reasoning)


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

    def build_api_kwargs_extras(self, *, reasoning_config: dict | None = None, model: str | None = None,
                                **context: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        return {}, {"reasoning_effort": cb_util.effort_from_reasoning_config(reasoning_config)}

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
