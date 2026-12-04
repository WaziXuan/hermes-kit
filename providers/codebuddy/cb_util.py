"""Hermes-independent helpers for the CodeBuddy provider (unit-tested without Hermes)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Iterable

# CodeBuddy's ACP effort ladder (config option ``thought_level``), lowest first.
EFFORT_LADDER = ("low", "medium", "high", "xhigh", "max")
# Hermes effort words that are not on CodeBuddy's ladder.
_ALIASES = {"none": "low", "minimal": "low", "ultra": "max"}
DEFAULT_EFFORT = "max"
DEFAULT_MODEL = "deepseek-v4.1-flash"
NPM_SCRIPT = Path("node_modules") / "@tencent-ai" / "codebuddy-code" / "bin" / "codebuddy"


def normalize_effort(value: Any) -> str | None:
    """Hermes effort word -> CodeBuddy ladder word, or None when unknown/empty."""
    text = str(value or "").strip().lower()
    text = _ALIASES.get(text, text)
    return text if text in EFFORT_LADDER else None


def effort_from_reasoning_config(reasoning_config: Any, default: str | None = None) -> str:
    """Effort to request for a turn: Hermes' reasoning_config, else CODEBUDDY_EFFORT, else max."""
    fallback = normalize_effort(default or os.getenv("CODEBUDDY_EFFORT")) or DEFAULT_EFFORT
    if isinstance(reasoning_config, dict):
        if reasoning_config.get("enabled") is False:
            return "low"
        return normalize_effort(reasoning_config.get("effort")) or fallback
    return fallback


def clamp_effort(requested: str, available: Iterable[str]) -> str | None:
    """Highest effort the model offers that is not above ``requested``; else its lowest; None if no list."""
    offered = [e for e in EFFORT_LADDER if e in {str(a).strip().lower() for a in available or ()}]
    if not offered:
        return None
    rank = EFFORT_LADDER.index(requested) if requested in EFFORT_LADDER else len(EFFORT_LADDER) - 1
    below = [e for e in offered if EFFORT_LADDER.index(e) <= rank]
    return below[-1] if below else offered[0]


def model_effort_options(session: dict[str, Any], model: str) -> list[str]:
    """effortOptions CodeBuddy advertises for ``model`` in a session/new result."""
    models = (session.get("models") or {}).get("availableModels") or []
    for entry in models if isinstance(models, list) else []:
        if isinstance(entry, dict) and entry.get("modelId") == model:
            opts = (entry.get("_meta") or {}).get("effortOptions") or []
            return [str(o.get("value")) for o in opts if isinstance(o, dict) and o.get("value")]
    return []


def resolve_launch(command: str | None, which=shutil.which) -> tuple[str, list[str]]:
    """``(executable, leading_args)`` that start CodeBuddy without cmd.exe.

    npm installs a ``codebuddy.cmd`` shim on Windows; running it through cmd.exe mangles empty
    arguments (``--tools ""``) and flashes a console, so call node with the CLI script directly.
    Anything that is not an npm shim is used as-is.
    """
    override = os.getenv("CODEBUDDY_COMMAND", "").strip()
    cmd = override or command or "codebuddy"
    resolved = which(cmd) or cmd
    path = Path(resolved)
    if path.suffix.lower() in (".cmd", ".bat", ".ps1", "") and (path.parent / NPM_SCRIPT).is_file():
        local_node = path.parent / "node.exe"
        node = str(local_node) if local_node.is_file() else (which("node") or "node")
        return node, [str(path.parent / NPM_SCRIPT)]
    return resolved, []


# ── per-model effort table ────────────────────────────────────────────────────────────────────

def efforts_table(session: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{model_id: {"name": display name, "efforts": [ladder order]}}`` from a session/new result."""
    table: dict[str, dict[str, Any]] = {}
    models = (session.get("models") or {}).get("availableModels") or []
    for entry in models if isinstance(models, list) else []:
        if not isinstance(entry, dict) or not entry.get("modelId"):
            continue
        mid = str(entry["modelId"])
        offered = {e.lower() for e in model_effort_options(session, mid)}
        table[mid] = {"name": str(entry.get("name") or mid),
                      "efforts": [e for e in EFFORT_LADDER if e in offered]}
    return table


def cache_path() -> Path:
    home = os.getenv("HERMES_HOME") or str(Path(os.getenv("LOCALAPPDATA") or Path.home()) / "hermes")
    return Path(home) / "cache" / "codebuddy-models.json"


def load_table(path: Path | None = None) -> dict[str, dict[str, Any]]:
    try:
        import json
        data = json.loads((path or cache_path()).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_table(table: dict[str, dict[str, Any]], path: Path | None = None) -> bool:
    """Write the table when it changed; True when written."""
    import json
    path = path or cache_path()
    if not table or load_table(path) == table:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(table, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def probe_session(timeout: float = 60.0) -> dict[str, Any]:
    """Start ``codebuddy --acp`` (stdlib only), return its session/new result, stop it."""
    import json
    import subprocess
    import tempfile
    import threading

    exe, lead = resolve_launch(None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.Popen([exe, *lead, "--acp", "--tools", "", "--strict-mcp-config", "--no-session-persistence"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                encoding="utf-8", errors="replace", cwd=cwd, creationflags=flags)
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        try:
            def call(i: int, method: str, params: dict) -> dict:
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("id") == i and "method" not in msg:
                        if "error" in msg:
                            raise RuntimeError(f"codebuddy {method}: {msg['error']}")
                        return msg.get("result") or {}
                    if "method" in msg and "id" in msg:  # refuse agent->client requests
                        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                                     "error": {"code": -32601, "message": "unsupported"}}) + "\n")
                        proc.stdin.flush()
                raise RuntimeError("codebuddy exited before answering")
            call(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                   "clientInfo": {"name": "hermes-kit", "version": "0"}})
            return call(2, "session/new", {"cwd": cwd, "mcpServers": []})
        finally:
            timer.cancel()
            proc.kill()
            proc.wait()


def norm_key(text: str) -> str:
    """Model id / display name -> comparison key ("DeepSeek-V4.1-Flash" == "deepseek-v4.1-flash")."""
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


# DeepSeek models sometimes answer with their native "DSML" tool-call markup instead of Hermes'
# <tool_call>{...}</tool_call> bridge, e.g.
#   <｜DSML｜function_calls><｜DSML｜invoke name="read_file">
#   <｜DSML｜parameter name="path" string="true">C:\x.pdf</｜DSML｜parameter></｜DSML｜invoke></｜DSML｜function_calls>
# Hermes would show that as text and stop. Rewrite it into the bridge format before Hermes parses it.
import json as _json
import re as _re

_BAR = r"[|｜]{1,2}\s*DSML\s*[|｜]{1,2}"
_DSML_WRAPPER_RE = _re.compile(rf"</?{_BAR}\s*[\w▁]*calls\s*>")
_DSML_INVOKE_RE = _re.compile(rf"<{_BAR}\s*invoke\s+name=\"([^\"]+)\"\s*>(.*?)</{_BAR}\s*invoke\s*>", _re.S)
_DSML_PARAM_RE = _re.compile(
    rf"<{_BAR}\s*parameter\s+name=\"([^\"]+)\"(?:\s+string=\"(true|false)\")?\s*>(.*?)</{_BAR}\s*parameter\s*>", _re.S)


def _dsml_value(raw: str, is_string: str | None) -> Any:
    if is_string != "false":
        return raw
    try:
        return _json.loads(raw)
    except ValueError:
        return raw.strip()


def dsml_to_tool_calls(text: str) -> str:
    """Replace DSML invoke elements in *text* with <tool_call> blocks and drop their calls wrapper
    (seen as both ``function_calls`` and `` calls``); text without DSML is returned as is."""
    if not text or "DSML" not in text or not _DSML_INVOKE_RE.search(text):
        return text

    def invoke(inv: "_re.Match[str]") -> str:
        args = {p.group(1): _dsml_value(p.group(3), p.group(2)) for p in _DSML_PARAM_RE.finditer(inv.group(2))}
        return "<tool_call>" + _json.dumps(
            {"type": "function", "function": {"name": inv.group(1), "arguments": _json.dumps(args, ensure_ascii=False)}},
            ensure_ascii=False) + "</tool_call>"

    out = _DSML_INVOKE_RE.sub(invoke, text)
    return _re.sub(r"\n{3,}", "\n\n", _DSML_WRAPPER_RE.sub("", out)).strip()


# --- Tool-call bridge transcript -------------------------------------------------------------------
# Hermes' stock ACP prompt renders only message *text*: the model never sees its own earlier
# <tool_call> blocks, and tool output appears as a plain "Tool:" turn. DeepSeek then imitates that
# shape: it announces a step without calling anything, or writes "Tool: {...} Assistant: ..." itself
# (a made-up transcript), and Hermes takes the text as the final answer. So this provider renders the
# transcript with the real calls and tagged results, states the rules, and retries once when a reply
# still breaks them.

BRIDGE_RULES = (
    "How tool use works here: Hermes parses your reply. To act, put one or more "
    "<tool_call>{...}</tool_call> blocks in it; Hermes runs them and the next turn shows their output "
    "as <tool_result> blocks. Rules:\n"
    "- Never write <tool_result>, \"Tool:\", \"User:\" or \"Assistant:\" yourself, and never invent tool output.\n"
    "- Do not only announce a next step (\"I'll ...\", \"Let me ...\"): emit its <tool_call> in the same reply.\n"
    "- A reply without any <tool_call> ends your work: send one only when the task is finished, "
    "as the final answer."
)

_LABELS = {"system": "System", "user": "User", "assistant": "Assistant", "tool": "Hermes", "context": "Context"}


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "").strip()
    if isinstance(content, list):
        parts = [item if isinstance(item, str) else str(_get(item, "text") or "") for item in content]
        return "\n".join(p.strip() for p in parts if p and p.strip())
    return str(content).strip()


def _call_block(call: Any) -> str:
    fn = _get(call, "function") or {}
    args = _get(fn, "arguments", "{}")
    if not isinstance(args, str):
        args = _json.dumps(args, ensure_ascii=False)
    body = {"id": _get(call, "id") or "", "type": "function",
            "function": {"name": _get(fn, "name") or "", "arguments": args}}
    return "<tool_call>" + _json.dumps(body, ensure_ascii=False) + "</tool_call>"


def render_transcript(messages: Iterable[Any]) -> str:
    """Conversation as prompt text, with the assistant's own tool calls and tagged tool results."""
    blocks: list[str] = []
    for m in messages or []:
        role = str(_get(m, "role") or "context").strip().lower()
        text = _text(_get(m, "content"))
        if role == "assistant":
            calls = [_call_block(c) for c in (_get(m, "tool_calls") or [])]
            body = "\n".join(x for x in [text, *calls] if x)
        elif role == "tool":
            name = _get(m, "name") or _get(m, "tool_name") or ""
            cid = _get(m, "tool_call_id") or ""
            body = f'<tool_result id="{cid}" name="{name}">\n{text}\n</tool_result>'
        else:
            body = text
        if body:
            blocks.append(f"{_LABELS.get(role, 'Context')}:\n{body}")
    return "\n\n".join(blocks)


def build_prompt(messages: Iterable[Any], head_sections: Iterable[str]) -> str:
    sections = [*(s for s in head_sections if s and s.strip()), BRIDGE_RULES]
    transcript = render_transcript(messages)
    if transcript:
        sections.append("Conversation transcript:\n\n" + transcript)
    sections.append("Continue the conversation from the latest user request or tool result.")
    return "\n\n".join(s.strip() for s in sections)


# a turn label or result tag the model wrote itself = the start of an invented transcript
_FAKE_TURN_RE = _re.compile(r"(?m)^[ \t]*(?:Tool|Tools|Assistant|User|System|Hermes)[ \t]*:|<tool_result\b|<tool>|</tool>")
_ANNOUNCE_RE = _re.compile(
    r"(?i)\b(let me|let's|i'll|i will|i am going to|i'm going to|next,? i|now i|first,? i|restarting|retrying)\b"
    r"|接下来|我来|我先|让我|现在开始|下面我")


def cut_fake_transcript(text: str) -> str:
    """Drop everything from the first invented turn label / result tag on (after the first real call:
    what follows a call's made-up result was written without its real output)."""
    text = text or ""
    first = text.find("</tool_call>")
    m = _FAKE_TURN_RE.search(text, 0 if first < 0 else first + len("</tool_call>"))
    return (text[:m.start()] if m else text).rstrip()


def bridge_problem(text: str, *, has_tools: bool) -> str | None:
    """Why a reply that carries no tool call should be retried, or None when it is a real final answer."""
    if not has_tools or "<tool_call>" in (text or ""):
        return None
    if _FAKE_TURN_RE.search(text or ""):
        return "wrote a made-up transcript (Tool:/Assistant: lines or tool output) instead of a <tool_call> block"
    stripped = (text or "").strip()
    if not stripped:
        return "was empty"
    tail = stripped[-300:]
    if len(stripped) < 800 and _ANNOUNCE_RE.search(tail) and not stripped.endswith("?"):
        return "announced a next step but contained no <tool_call> block"
    return None


def retry_prompt(prompt: str, reply: str, problem: str) -> str:
    return (f"{prompt}\n\nAssistant (rejected draft, not shown to anyone):\n{reply.strip()[:2000]}\n\n"
            f"Hermes:\nThat draft {problem}. Write the reply again: emit the <tool_call> block(s) for your next "
            "step now, or, if the task is truly finished, give the final answer.")


_CALL_RE = _re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", _re.S)
_BAD_ESCAPE_RE = _re.compile(r'\\(?!["\\/bfnrtu])')


def _repair_call(body: str) -> str | None:
    """A <tool_call> body as Hermes' parser wants it (id/type/function{name, arguments-string}), or None."""
    obj = None
    for candidate in (body, _BAD_ESCAPE_RE.sub(r"\\\\", body)):  # Windows paths: C:\Users -> C:\Users
        try:
            obj = _json.loads(candidate)
            break
        except ValueError:
            continue
    if not isinstance(obj, dict):
        return None
    fn = obj.get("function") if isinstance(obj.get("function"), dict) else obj  # bare {"name","arguments"}
    name = fn.get("name") or obj.get("tool") or obj.get("tool_name")
    if not isinstance(name, str) or not name.strip():
        return None
    args = fn.get("arguments", fn.get("parameters", obj.get("args", {})))
    if not isinstance(args, str):
        args = _json.dumps(args if args is not None else {}, ensure_ascii=False)
    out = {"type": "function", "function": {"name": name.strip(), "arguments": args}}
    if isinstance(obj.get("id"), str) and obj["id"].strip():
        out["id"] = obj["id"]
    return _json.dumps(out, ensure_ascii=False)


def repair_tool_calls(text: str) -> str:
    """Rewrite <tool_call> blocks into the exact shape Hermes parses (bad escapes, missing function wrapper);
    blocks that cannot be read are left as they are."""
    if not text or "<tool_call>" not in text:
        return text

    def fix(m: "_re.Match[str]") -> str:
        fixed = _repair_call(m.group(1))
        return f"<tool_call>{fixed}</tool_call>" if fixed else m.group(0)

    return _CALL_RE.sub(fix, text)
