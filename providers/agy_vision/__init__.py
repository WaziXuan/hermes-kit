"""agy-vision: Hermes' vision_analyze on the Antigravity plan (Gemini) through ``agy acp``.

The antigravity-oauth provider drives ``agy --print`` with text only, so images never reach Gemini and
vision_analyze answers "no image attached". ``agy acp`` accepts ACP image content blocks
(promptCapabilities.image), so this provider sends the request's images as such blocks. It is meant
for ``auxiliary.vision`` (bootstrap.ps1 sets provider agy-vision, model gemini-4-hydrogen-low); agy's
own tools are not offered anything to do, and permission requests are refused by Hermes' ACP client.
Linked into ``$HERMES_HOME/plugins/model-providers/agy-vision`` by hermes-kit's bootstrap.ps1.
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

from agent import acp_client as _acp
from agent.acp_client import ACPClient
from providers import register_provider
from providers.base import ProviderProfile

try:
    from . import vision_util
except ImportError:  # imported as a flat module (tests)
    import vision_util  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-4-hydrogen-low"


class AsyncAcpClient:
    """Async facade for Hermes' auxiliary path (vision_analyze awaits chat.completions.create).
    ACPClient declares itself async-safe but its create is synchronous; run it in a thread."""

    def __init__(self, sync_client: Any):
        self._sync = sync_client
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        return await asyncio.to_thread(self._sync.chat.completions.create, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sync, name)


class AgyVisionClient(ACPClient):
    HERMES_ASYNC_CLIENT = AsyncAcpClient
    default_command = "agy"
    default_args = ("acp",)
    command_env_vars = ("ANTIGRAVITY_COMMAND",)
    marker_base_url = "acp://agy-vision"
    placeholder_model = "agy"
    label = "Antigravity vision"
    missing_command_hint = "Install the Antigravity CLI (agy) or set ANTIGRAVITY_COMMAND."
    auth_required_hint = "Sign in once by running `agy` in a terminal."

    def _create_chat_completion(self, *, model: str | None = None, messages: list[dict[str, Any]] | None = None,
                                timeout: Any = None, stream: bool = False, **_: Any) -> Any:
        text, images = vision_util.split_messages(messages or [])
        requested = str(model or "").strip()
        if not requested or requested == self.placeholder_model:
            requested = DEFAULT_MODEL
        with self._session(_acp._effective_timeout(timeout), allow_file_requests=False) as (session, request):
            sid = str(session.get("sessionId") or "").strip()
            selection = _acp._model_selection_request(
                session, vision_util.pick_model(requested, session), placeholder=self.placeholder_model)
            if selection is not None:
                request(*selection)
            blocks = [{"type": "image", "mimeType": mime, "data": data} for mime, data in images]
            blocks.append({"type": "text", "text": text or "Describe the image."})
            out: list[str] = []
            thoughts: list[str] = []
            request("session/prompt", {"sessionId": sid, "prompt": blocks}, text_parts=out, reasoning_parts=thoughts)
        message = SimpleNamespace(content="".join(out).strip(), tool_calls=None, reasoning=None,
                                  reasoning_content=None, reasoning_details=None)
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0, total_tokens=0,
                                  prompt_tokens_details=SimpleNamespace(cached_tokens=0)),
            model=requested)
        return _acp._completion_to_stream_chunks(completion) if stream else completion


class AgyVisionProfile(ProviderProfile):
    def create_client(self, **client_kwargs: Any) -> Any:
        return AgyVisionClient(**client_kwargs)


agy_vision_profile = AgyVisionProfile(
    name="agy-vision",
    aliases=("antigravity-vision",),
    display_name="Antigravity vision (agy acp)",
    description="Gemini image understanding on your Antigravity plan, for auxiliary.vision",
    signup_url="https://antigravity.google/cli",
    base_url="acp://agy-vision",
    api_mode="chat_completions",
    auth_type="external_process",
    process_command="agy",
    process_args=("acp",),
    process_command_env_vars=("ANTIGRAVITY_COMMAND",),
    default_aux_model=DEFAULT_MODEL,
    fallback_models=(DEFAULT_MODEL, "gemini-4-hydrogen-medium", "gemini-4-hydrogen-high"),
    supports_vision=True,
)

register_provider(agy_vision_profile)
