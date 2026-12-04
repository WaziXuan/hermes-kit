"""Approval rules: which tool calls need the user's yes before they run.

Returns a Hermes pre_tool_call directive. Everything matched goes to Hermes' human-approval gate
(``action: approve``) — a dialog in Desktop, a prompt in the CLI, and a refusal when nobody is there to
answer (unattended modes default to deny). The agent cannot approve itself: there is no in-band marker.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

PLUGIN = "hermes-kit"

# Tools whose arguments carry shell/Python text to scan.
_CODE_TOOLS = {"terminal", "process_manage", "process", "execute_code"}

# Mail-sending MCP tools on any server (Gmail connector, others later). Drafts and reads are not matched.
_SEND_TOOL = re.compile(r"^mcp__[A-Za-z0-9_]+__(send_message|send_mail|send_email|send_draft|forward|reply|reply_all)$")

RULES: list[tuple[str, str]] = [
    ("package install", r"\b(pip3?|uv\s+pip|python3?\s+-m\s+pip|py\s+-m\s+pip)\s+install\b"),
    ("package install", r"\buv\s+(add|tool\s+install|sync)\b"),
    ("package install", r"\b(npm|pnpm)\s+(i|install|add)\b|\byarn\s+(add|global\s+add)\b|\bbun\s+(add|install)\b"),
    ("package install", r"\bnpx\s+(-y|--yes)\b"),
    ("package install", r"\b(winget|choco|scoop)\s+(install|upgrade)\b|\bcargo\s+install\b|\bgo\s+install\b"),
    ("package install", r"\b(Install-Module|Install-Package|Add-AppxPackage|msiexec)\b|\bapt(-get)?\s+install\b|\bbrew\s+install\b"),
    ("download", r"\bcurl\b[^\n|]*\s(-o|-O|--output|--remote-name)\b|\bwget\b|\b(Invoke-WebRequest|iwr)\b[^\n]*-OutFile\b|\bStart-BitsTransfer\b"),
    ("download", r"\b(huggingface-cli|hf)\s+download\b|\bgit\s+lfs\s+pull\b"),
    ("persistence", r"\bschtasks(\.exe)?\s+/(create|change)\b|\b(Register|Set)-ScheduledTask\b|\bNew-Service\b|\bsc(\.exe)?\s+(create|config)\b"),
    ("persistence", r"\breg(\.exe)?\s+add\b|\bCurrentVersion\\Run\b|\\Startup\\|\bsystemctl\s+(--user\s+)?enable\b|\bcrontab\s+-e?\b"),
    ("publish", r"\bgit\s+push\b|\bgh\s+(pr|issue|release|repo)\s+(create|edit|delete|merge)\b|\bnpm\s+publish\b|\btwine\s+upload\b"),
]
_COMPILED = [(kind, re.compile(pat, re.I)) for kind, pat in RULES]


def _digest(*parts: Any) -> str:
    blob = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return []


def _short(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# Plugin setting -> rule kind it switches off (Desktop -> Plugins -> hermes-kit).
SETTING_KINDS = {"guard_installs": "package install", "guard_downloads": "download",
                 "guard_persistence": "persistence", "guard_publish": "publish", "guard_mail": "mail"}


def decide(tool_name: Optional[str], args: Any, off: frozenset = frozenset()) -> Optional[dict]:
    """``off``: rule kinds the user switched off in the plugin settings (default: everything guarded)."""
    name = str(tool_name or "")
    args = args if isinstance(args, dict) else {}

    if "mail" not in off and _SEND_TOOL.match(name):
        to = args.get("to") or args.get("recipients") or args.get("cc") or ""
        subject = args.get("subject") or ""
        target = f"to {to}" if to else (f"draft/thread {args.get('draft_id') or args.get('thread_id') or args.get('message_id') or '?'}")
        msg = f"Send email {target}" + (f" — subject: {subject}" if subject else "")
        return {"action": "approve", "message": _short(msg, 300),
                "rule_key": f"{PLUGIN}:mail:{_digest(name, args)}"}

    if name in _CODE_TOOLS:
        text = "\n".join(_strings(args))
        for kind, rx in _COMPILED:
            if kind in off:
                continue
            m = rx.search(text)
            if m:
                line = next((ln for ln in text.splitlines() if rx.search(ln)), m.group(0))
                return {"action": "approve",
                        "message": f"{kind}: {_short(line)}",
                        "rule_key": f"{PLUGIN}:{kind.replace(' ', '-')}:{_digest(name, text)}"}
    return None
