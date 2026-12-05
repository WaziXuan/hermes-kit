"""Give /btw the work done so far in a turn that is still running.

Hermes' ``agent.side_question.trim_snapshot_for_fork`` drops trailing messages until the snapshot
ends with an assistant TEXT reply. In a long first turn (one user message, then nothing but tool
calls and tool results) there is no such reply, so everything is dropped and the side question is
answered from an empty conversation ("history=0" in agent.log; the model says it has no context).

The replacement keeps the snapshot up to the last point where every tool call has its result, and
closes it with a short assistant note that the main task is still running, so role alternation stays
valid on strict providers and the replayed prefix is unchanged (prompt cache still warm). When
Hermes' own trim already keeps at least as much, its result is used unchanged.

Built against Hermes Agent v0.23.5 (agent/side_question.py). Patching fails quietly: /btw then
behaves exactly as before.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

IN_PROGRESS_NOTE = (
    "(Snapshot taken while the main task is still running: the tool calls and results above are the "
    "work done so far in the current turn; it has not finished yet.)"
)


def _call_ids(msg: dict) -> set:
    ids = set()
    for call in msg.get("tool_calls") or []:
        if isinstance(call, dict) and call.get("id"):
            ids.add(call["id"])
    return ids


def trim_keeping_progress(history: Optional[list], original: Callable[[Optional[list]], list]) -> list:
    """``original(history)``, or a longer snapshot ending after the last fully resolved tool round."""
    msgs = list(history or [])
    base = original(msgs)
    end = None  # index of the last message after which the transcript is consistent
    pending: set = set()
    for i, msg in enumerate(msgs):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "assistant":
            pending = _call_ids(msg)
            if not msg.get("tool_calls"):
                end = i
        elif role == "tool":
            pending.discard(msg.get("tool_call_id"))
            if not pending:
                end = i
        else:
            pending = set()
    if end is None or end + 1 <= len(base):
        return base
    kept = msgs[:end + 1]
    if kept[-1].get("role") == "tool":
        kept.append({"role": "assistant", "content": IN_PROGRESS_NOTE})
    return kept


def install() -> bool:
    """Swap Hermes' trim for :func:`trim_keeping_progress`. True when patched (or already)."""
    try:
        from agent import side_question
    except Exception:  # not inside Hermes (tests) or internals moved
        return False
    current = getattr(side_question, "trim_snapshot_for_fork", None)
    if not callable(current):
        logger.warning("hermes-kit: /btw snapshot fix skipped (trim_snapshot_for_fork not found)")
        return False
    if getattr(current, "_hermes_kit", False):
        return True

    def trim_snapshot_for_fork(history: Optional[list[dict[str, Any]]]) -> list[dict[str, Any]]:
        try:
            return trim_keeping_progress(history, current)
        except Exception:
            logger.warning("hermes-kit: /btw snapshot fix failed; using Hermes' trim", exc_info=True)
            return current(history)

    trim_snapshot_for_fork._hermes_kit = True  # type: ignore[attr-defined]
    trim_snapshot_for_fork.__wrapped__ = current  # type: ignore[attr-defined]
    side_question.trim_snapshot_for_fork = trim_snapshot_for_fork
    return True
