"""Hermes-independent helpers for agy-vision (unit-tested without Hermes)."""
from __future__ import annotations

import re
from typing import Any, Iterable

_DATA_URL = re.compile(r"^data:(image/[\w.+-]+);base64,(.+)$", re.S)
_LABELS = {"system": "Instructions", "user": "", "assistant": "Earlier answer"}


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def split_messages(messages: Iterable[Any]) -> tuple[str, list[tuple[str, str]]]:
    """OpenAI chat messages -> (prompt text, [(mime, base64), ...]). Images come as image_url parts
    holding data: URLs (vision_analyze embeds the file); other URLs are kept as text references."""
    texts: list[str] = []
    images: list[tuple[str, str]] = []
    for m in messages or []:
        role = str(_get(m, "role") or "user").lower()
        content = _get(m, "content")
        parts = content if isinstance(content, list) else [content]
        chunk: list[str] = []
        for part in parts:
            if part is None:
                continue
            if isinstance(part, str):
                chunk.append(part)
                continue
            kind = _get(part, "type")
            if kind == "text":
                chunk.append(str(_get(part, "text") or ""))
            elif kind in ("image_url", "input_image"):
                url = _get(part, "image_url")
                url = _get(url, "url") if not isinstance(url, str) else url
                url = str(url or _get(part, "url") or "")
                hit = _DATA_URL.match(url)
                if hit:
                    images.append((hit.group(1), hit.group(2).strip()))
                elif url:
                    chunk.append(f"[image: {url}]")
        body = "\n".join(c.strip() for c in chunk if c and c.strip())
        if body:
            label = _LABELS.get(role, role.title())
            texts.append(f"{label}:\n{body}" if label else body)
    return "\n\n".join(texts), images


def pick_model(requested: str, session: dict) -> str:
    """The session's model id for ``requested``: exact id, else the family's low variant
    ("gemini-4-hydrogen" -> "gemini-4-hydrogen-low"), else requested unchanged."""
    models = (session.get("models") or {}).get("availableModels") or []
    ids = [str(m.get("modelId")) for m in models if isinstance(m, dict) and m.get("modelId")]
    if not ids or requested in ids:
        return requested
    for suffix in ("-low", "-medium", "-high"):
        if requested + suffix in ids:
            return requested + suffix
    return requested
