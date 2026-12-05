"""Read-only index over the memories other agents on this PC keep: Claude Code, Codex, WorkBuddy and Google
Antigravity. Pure Python, no Hermes imports, no network: files are read where those apps keep them, cut into
short entries and ranked with BM25 (latin words + CJK bigrams). Nothing is copied or written anywhere."""
from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable

SOURCES = ("claude", "codex", "workbuddy", "antigravity")
LABELS = {"claude": "Claude Code", "codex": "Codex", "workbuddy": "WorkBuddy", "antigravity": "Antigravity"}
MAX_FILE_BYTES = 2_000_000  # one memory file larger than this is skipped, not read
CHUNK_CHARS = 1200
_STOP = frozenset("""a an and are as at be but by can do does for from has have how i if in into is it its me my no not
of on or our so than that the their them then there these they this to us was we were what when where which who why
will with you your""".split())
# Chinese filler pairs that match almost everything (questions, "the user ...")
_CJK_STOP = frozenset("怎么 什么 一下 可以 这个 那个 我们 你们 他们 是不 不是 就是 现在 没有 用户 一个 如果 然后 还是 已经 因为 所以 的话 能不 不能 要不 吗 的 了 是 在 我 你".split())
_WORD = re.compile(r"[a-z0-9][a-z0-9_\-.]*[a-z0-9]|[a-z0-9]")
_CJK = re.compile(r"[㐀-鿿豈-﫿぀-ヿ가-힯]+")
_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")


@dataclass
class Entry:
    source: str
    path: str
    title: str
    text: str
    mtime: float
    tokens: dict = field(default_factory=dict, repr=False)
    length: int = 0
    project: str = ""          # Claude Code project folder the memory belongs to ("" = global / other apps)
    also_in: tuple = ()        # search results only: projects holding an identical copy


def project_of(source: str, path: Path) -> str:
    r"""Claude Code keeps memories per project: ``projects/<folder>/memory/x.md``, the folder being the project's
    path with ``:``, ``\`` and ``/`` turned into ``-`` (``D:\Work\app`` -> ``D--Work-app``). That folder name is
    the label; it cannot be turned back into the path reliably (``-`` is ambiguous)."""
    path = Path(path)
    if source == "claude" and path.parent.name == "memory" and path.parent.parent.parent.name == "projects":
        return path.parent.parent.name
    return ""


def tokenize(text: str) -> list[str]:
    text = text.lower()
    out = [w.strip("-.") for w in _WORD.findall(text)]
    out = [w for w in out if w and w not in _STOP and not w.isdigit() or (w.isdigit() and len(w) >= 4)]
    for run in _CJK.findall(text):
        grams = [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
        out.extend(g for g in grams if g not in _CJK_STOP)
    return out


# -- where each app keeps its memory ----------------------------------------------------------------------------

def _home(env: str, *default: str) -> Path:
    value = os.environ.get(env)
    return Path(value).expanduser() if value else Path.home().joinpath(*default)


def source_files(source: str) -> list[Path]:
    """The memory files ``source`` keeps on this PC (existing ones only)."""
    files: list[Path] = []
    if source == "claude":
        root = _home("CLAUDE_CONFIG_DIR", ".claude")
        files += [p for p in root.glob("projects/*/memory/*.md") if p.name != "MEMORY.md"]
        files += [root / "CLAUDE.md"]
    elif source == "codex":
        root = _home("CODEX_HOME", ".codex")
        mem = root / "memories"
        files += [mem / "memory_summary.md", mem / "MEMORY.md", mem / "raw_memories.md", root / "AGENTS.md"]
        files += sorted(mem.glob("rollout_summaries/*.md"))
    elif source == "workbuddy":
        root = _home("WORKBUDDY_HOME", ".workbuddy")
        files += sorted(root.glob("memory/*_memory.md")) + sorted(root.glob("app/memory/*.md"))
    elif source == "antigravity":
        root = _home("GEMINI_HOME", ".gemini")
        files += [root / "GEMINI.md"] + sorted(root.glob("antigravity/knowledge/**/*.md"))
    return [p for p in files if p.is_file()]


def survey(sources: Iterable[str] = SOURCES) -> dict[str, dict]:
    """``{source: {files, bytes}}`` for what each app has on this PC (for the first-run question)."""
    out = {}
    for s in sources:
        fs = source_files(s)
        out[s] = {"files": len(fs), "bytes": sum(_size(p) for p in fs)}
    return out


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


# -- cutting files into entries ---------------------------------------------------------------------------------

def _frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    meta = {}
    for line in text[3:end].splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("'\"")
    return meta, text[end + 4:].lstrip("\n")


def _workbuddy_body(text: str) -> str:
    m = re.search(r"RAW_JSON_START\s*(\{.*?\})\s*RAW_JSON_END", text, re.S)
    if m:
        try:
            return str(json.loads(m.group(1)).get("memoryBlock") or "")
        except ValueError:
            pass
    m = re.search(r"## Memory Block\s*(.*?)(?:\n---|\Z)", text, re.S)
    return m.group(1).strip() if m else text


def _pieces(body: str) -> list[str]:
    """Paragraph-packed pieces of at most CHUNK_CHARS (a longer paragraph is hard-cut)."""
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", body):
        para = para.strip()
        while len(para) > CHUNK_CHARS:
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:CHUNK_CHARS])
            para = para[CHUNK_CHARS:]
        if not para:
            continue
        if cur and len(cur) + len(para) + 2 > CHUNK_CHARS:
            out.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        out.append(cur)
    return out


def entries_from(source: str, path: Path, text: str, mtime: float) -> list[Entry]:
    meta, body = _frontmatter(text)
    if source == "workbuddy":
        body = _workbuddy_body(body)
    base = meta.get("description") or meta.get("name") or path.stem
    project = project_of(source, path)
    out: list[Entry] = []
    heads: list[str] = []
    section: list[str] = []

    def flush():
        joined = "\n".join(section).strip()
        if not joined:
            return
        title = " › ".join([base] + heads[-2:]) if heads else base
        for piece in _pieces(joined):
            out.append(Entry(source, str(path), title, piece, mtime, project=project))

    for line in body.splitlines():
        m = _HEADING.match(line)
        if m:
            flush()
            section = []
            level = len(m.group(1))
            heads = heads[:level - 1] + [m.group(2)]
            continue
        section.append(line)
    flush()
    return out


# -- the index --------------------------------------------------------------------------------------------------

class MemoryIndex:
    """BM25 over every entry of the enabled sources; rebuilt when a file is added, removed or changed
    (checked at most every ``recheck`` seconds)."""

    def __init__(self, sources: Iterable[str], recheck: float = 60.0,
                 lister: Callable[[str], list[Path]] = source_files):
        self.sources = tuple(s for s in sources if s in SOURCES)
        self.recheck = recheck
        self._lister = lister
        self._fingerprint: tuple = ()
        self._checked = 0.0
        self.entries: list[Entry] = []
        self._df: dict[str, int] = {}
        self._avg = 1.0

    def _scan(self) -> tuple:
        rows = []
        for s in self.sources:
            for p in self._lister(s):
                try:
                    st = p.stat()
                except OSError:
                    continue
                rows.append((s, str(p), st.st_mtime_ns, st.st_size))
        return tuple(sorted(rows))

    def refresh(self, force: bool = False) -> bool:
        now = time.monotonic()
        if not force and self._fingerprint and now - self._checked < self.recheck:
            return False
        self._checked = now
        fp = self._scan()
        if fp == self._fingerprint and not force:
            return False
        entries: list[Entry] = []
        for source, path, mtime_ns, size in fp:
            if size > MAX_FILE_BYTES:
                continue
            try:
                text = Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            entries += entries_from(source, Path(path), text, mtime_ns / 1e9)
        # identical copies (memory synced into several projects) are indexed once: the newest copy, with the
        # other projects holding it in ``also_in``
        newest: dict[tuple, Entry] = {}
        where: dict[tuple, set] = {}
        for e in entries:
            key = (e.source, e.title, " ".join(e.text.split()))
            where.setdefault(key, set()).add(e.project)
            if key not in newest or (e.mtime, e.project) > (newest[key].mtime, newest[key].project):
                newest[key] = e
        entries = []
        for key, e in newest.items():
            others = tuple(sorted(p for p in where[key] if p and p != e.project))
            entries.append(replace(e, also_in=others) if others else e)
        df: dict[str, int] = {}
        for e in entries:
            toks = tokenize(e.title) * 2 + tokenize(e.text)
            counts: dict[str, int] = {}
            for t in toks:
                counts[t] = counts.get(t, 0) + 1
            e.tokens, e.length = counts, len(toks)
            for t in counts:
                df[t] = df.get(t, 0) + 1
        self.entries, self._df = entries, df
        self._avg = (sum(e.length for e in entries) / len(entries)) if entries else 1.0
        self._fingerprint = fp
        return True

    def search(self, query: str, limit: int = 5, source: str | None = None,
               min_score: float = 3.0, relative: float = 0.35) -> list[tuple[float, Entry]]:
        self.refresh()
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms or not self.entries:
            return []
        n, k1, b = len(self.entries), 1.2, 0.75
        idf = {t: math.log(1 + (n - self._df.get(t, 0) + 0.5) / (self._df.get(t, 0) + 0.5)) for t in terms}
        scored = []
        for e in self.entries:
            if source and e.source != source:
                continue
            s = 0.0
            for t in terms:
                f = e.tokens.get(t)
                if f:
                    s += idf[t] * f * (k1 + 1) / (f + k1 * (1 - b + b * e.length / self._avg))
            if s > 0:
                scored.append((s, e))
        scored.sort(key=lambda x: (-x[0], x[1].project))
        # the same text in several places (memory synced into every project) is one result, listing the other
        # projects; different texts that happen to share a file name stay separate
        groups: dict[tuple, list] = {}
        for s, e in scored:
            groups.setdefault((e.source, " ".join(e.text.split())), []).append((s, e))
        scored = []
        for hits in groups.values():
            s, e = hits[0]
            others = tuple(sorted({p for _, h in hits for p in (h.project, *h.also_in) if p and p != e.project}))
            scored.append((s, replace(e, also_in=others) if others else e))
        scored.sort(key=lambda x: -x[0])
        if not scored or scored[0][0] < min_score:
            return []
        top = scored[0][0]
        return [x for x in scored if x[0] >= top * relative][:limit]


if __name__ == "__main__":  # `python index.py survey`: what each app keeps here (bootstrap's first-run question)
    import sys
    if sys.argv[1:2] == ["survey"]:
        print(json.dumps(survey()))
