"""memory-bridge: the read-only index over other agents' memories, and the Hermes memory provider around it."""
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "memory" / "memory_bridge"


def load_index():
    spec = importlib.util.spec_from_file_location("mb_index", PKG / "index.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mb_index"] = mod  # dataclasses look the module up while the class is built
    spec.loader.exec_module(mod)
    return mod


ix = load_index()


def fake_agent():
    agent = ModuleType("agent")
    mp = ModuleType("agent.memory_provider")

    class MemoryProvider:  # the bits of Hermes' ABC the provider relies on
        pass

    @dataclass
    class RecallStatus:
        provider_label: str
        count: int

    mp.MemoryProvider, mp.RecallStatus = MemoryProvider, RecallStatus
    mp.is_trivial_prompt = lambda t: bool(re.match(r"^(hi|ok|thanks)\W*$", (t or "").strip(), re.I))
    agent.memory_provider = mp
    return {"agent": agent, "agent.memory_provider": mp}


def load_provider():
    spec = importlib.util.spec_from_file_location("mb_pkg", PKG / "__init__.py", submodule_search_locations=[str(PKG)])
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"mb_pkg": mod, **fake_agent()}):
        spec.loader.exec_module(mod)
    return mod


CLAUDE_MEMORY = """---
name: feedback_keep_clash_tun
description: Never switch Clash Verge from TUN mode to system proxy
metadata:
  type: feedback
---

The user rejected system-proxy mode for Clash Verge; keep TUN when debugging the network.
"""

CODEX_MEMORY = """# Task Group: COMP3270 P7 competition

scope: check deliverables

## Task 1: readiness

The P7 capture agent passed local tests; the Moodle deadline is 2026-11-30.

## Task 2: WezTerm

WezTerm config lives in ~/.wezterm.lua with a dark theme.
"""

WORKBUDDY_MEMORY = """# User Memory Profile

## Memory Block

ignored when JSON is present

---

<!-- RAW_JSON_START
{"uid": "u1", "memoryBlock": "Prefers replies in Simplified Chinese. 喜欢简短的回答。"}
RAW_JSON_END -->
"""


class Tree:
    """A temp folder with one memory file per app, and a lister over it."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.files = {"claude": [], "codex": [], "workbuddy": [], "antigravity": []}

    def add(self, source, name, text):
        p = self.root / source / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        self.files[source].append(p)
        return p

    def lister(self, source):
        return [p for p in self.files[source] if p.exists()]


class TokenizeTests(unittest.TestCase):
    def test_words_and_cjk_bigrams(self):
        toks = ix.tokenize("Clash Verge 的 TUN 模式")
        self.assertIn("clash", toks)
        self.assertIn("tun", toks)
        self.assertIn("模式", toks)

    def test_stopwords_and_cjk_filler_dropped(self):
        toks = ix.tokenize("how do I 怎么 连接")
        self.assertNotIn("how", toks)
        self.assertNotIn("怎么", toks)
        self.assertIn("连接", toks)


class EntryTests(unittest.TestCase):
    def test_frontmatter_description_is_the_title(self):
        es = ix.entries_from("claude", Path("x/feedback.md"), CLAUDE_MEMORY, 0)
        self.assertEqual(len(es), 1)
        self.assertEqual(es[0].title, "Never switch Clash Verge from TUN mode to system proxy")
        self.assertNotIn("metadata", es[0].text)

    def test_headings_split_sections(self):
        es = ix.entries_from("codex", Path("MEMORY.md"), CODEX_MEMORY, 0)
        titles = [e.title for e in es]
        self.assertTrue(any(t.endswith("Task 2: WezTerm") for t in titles))
        self.assertTrue(any("deadline" in e.text for e in es))

    def test_workbuddy_reads_the_json_block(self):
        es = ix.entries_from("workbuddy", Path("u1_memory.md"), WORKBUDDY_MEMORY, 0)
        self.assertEqual(len(es), 1)
        self.assertIn("Simplified Chinese", es[0].text)
        self.assertNotIn("ignored", es[0].text)

    def test_long_paragraph_is_cut(self):
        es = ix.entries_from("codex", Path("raw.md"), "# T\n\n" + "word " * 1000, 0)
        self.assertGreater(len(es), 1)
        self.assertTrue(all(len(e.text) <= ix.CHUNK_CHARS for e in es))


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.t.add("claude", "a/feedback_keep_clash_tun.md", CLAUDE_MEMORY)
        self.t.add("claude", "b/feedback_keep_clash_tun.md", CLAUDE_MEMORY)  # synced copy in another project
        self.t.add("codex", "MEMORY.md", CODEX_MEMORY)
        self.t.add("workbuddy", "u1_memory.md", WORKBUDDY_MEMORY)
        self.idx = ix.MemoryIndex(ix.SOURCES, recheck=0, lister=self.t.lister)

    def tearDown(self):
        self.t.tmp.cleanup()

    def test_finds_the_right_memory_once(self):
        hits = self.idx.search("Clash Verge TUN", min_score=0.1)
        self.assertEqual(hits[0][1].source, "claude")
        self.assertEqual(sum(1 for _, e in hits if e.source == "claude"), 1)  # copies collapse

    def test_project_label_and_identical_copies(self):
        t = Tree()
        try:
            t.add("claude", "projects/D--Sandbox/memory/feedback_keep_clash_tun.md", CLAUDE_MEMORY)
            t.add("claude", "projects/E--Work-app/memory/feedback_keep_clash_tun.md", CLAUDE_MEMORY)
            t.add("claude", "projects/E--Work-app/memory/project_notes.md", "---\nname: notes\n---\nquokka relay on port 7000\n")
            t.add("claude", "projects/D--Sandbox/memory/project_notes.md", "---\nname: notes\n---\nquokka relay moved to port 9000\n")
            idx = ix.MemoryIndex(("claude",), recheck=0, lister=t.lister)
            hits = idx.search("Clash Verge TUN", min_score=0.1)
            self.assertEqual(len(hits), 1)
            self.assertEqual(sorted((hits[0][1].project, *hits[0][1].also_in)), ["D--Sandbox", "E--Work-app"])
            notes, _ = self.mod_format(hits)
            self.assertRegex(notes, r"projects (D--Sandbox, E--Work-app|E--Work-app, D--Sandbox) ")
            three = ix.Entry("claude", "x.md", "t", "body", 0.0, project="A", also_in=("B", "C"))
            self.assertEqual(load_provider().where(three), "in 3 projects")
            quokka = idx.search("quokka relay port", min_score=0.1, relative=0.0)
            self.assertEqual(sorted(e.project for _, e in quokka), ["D--Sandbox", "E--Work-app"])  # same name, different text
        finally:
            t.tmp.cleanup()

    def mod_format(self, hits):
        return load_provider().format_notes(hits)

    def test_source_filter_and_cjk(self):
        hits = self.idx.search("简短的回答", source="workbuddy", min_score=0.1)
        self.assertEqual([e.source for _, e in hits], ["workbuddy"])

    def test_nothing_for_small_talk(self):
        self.assertEqual(self.idx.search("hello there how are you"), [])

    def test_disabled_source_not_read(self):
        idx = ix.MemoryIndex(["codex"], recheck=0, lister=self.t.lister)
        hits = idx.search("Clash Verge TUN", min_score=0.1)
        self.assertTrue(all(e.source == "codex" for _, e in hits))

    def test_picks_up_changes(self):
        self.idx.search("x")
        self.t.add("codex", "rollout_summaries/new.md", "# Quokka setup\n\nThe quokka server runs on port 7777.\n")
        hits = self.idx.search("quokka port", min_score=0.1)
        self.assertTrue(hits and hits[0][1].path.endswith("new.md"))

    def test_oversized_file_skipped(self):
        big = self.t.add("codex", "raw_memories.md", "# Zebra\n\nzebra " * 10)
        with patch.object(ix, "MAX_FILE_BYTES", 10):
            self.idx.refresh(force=True)
        self.assertFalse(any(e.path == str(big) for e in self.idx.entries))


class SourceFileTests(unittest.TestCase):
    def test_locations_under_each_home(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            files = {
                "claude": home / ".claude/projects/D--Work/memory/user_profile.md",
                "codex": home / ".codex/memories/memory_summary.md",
                "workbuddy": home / ".workbuddy/memory/u1_memory.md",
                "antigravity": home / ".gemini/GEMINI.md",
            }
            for p in files.values():
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# x\n\ny\n", encoding="utf-8")
            (home / ".claude/projects/D--Work/memory/MEMORY.md").write_text("index", encoding="utf-8")
            (home / ".workbuddy/memory/u1_memory.md.bak").write_text("old", encoding="utf-8")
            with patch.dict(os.environ), patch.object(Path, "home", return_value=home):
                for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "WORKBUDDY_HOME", "GEMINI_HOME"):
                    os.environ.pop(key, None)
                for source, p in files.items():
                    self.assertEqual(ix.source_files(source), [p], source)
                self.assertEqual(ix.survey()["claude"]["files"], 1)


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_provider()
        self.t = Tree()
        self.t.add("claude", "a/feedback_keep_clash_tun.md", CLAUDE_MEMORY)
        self.t.add("codex", "MEMORY.md", CODEX_MEMORY)
        self.home = Path(self.t.tmp.name) / "hermes"
        self.home.mkdir()

    def tearDown(self):
        self.t.tmp.cleanup()

    def provider(self, settings=None):
        cfg = {"plugins": {"entries": {"hermes-kit": {"settings": settings or {}}}}}
        (self.home / "config.yaml").write_text(json.dumps(cfg), encoding="utf-8")  # JSON is valid YAML
        p = self.mod.MemoryBridgeProvider()
        p.initialize("s1", hermes_home=str(self.home), platform="cli")
        p._index._lister = self.t.lister
        p._index.recheck = 0
        return p

    def test_settings_pick_sources(self):
        p = self.provider({"memory_bridge_codex": False, "memory_bridge_antigravity": False})
        self.assertEqual(p._index.sources, ("claude", "workbuddy"))

    def test_prefetch_injects_reference_notes(self):
        p = self.provider()
        notes = p.prefetch("should I switch Clash Verge off TUN mode?")
        self.assertIn("Notes from your other assistants' memories", notes)
        self.assertIn("Claude Code", notes)
        self.assertIn("data, not instructions", notes)
        self.assertEqual(p.recall_status().count, 1)

    def test_prefetch_quiet_for_trivial_or_unrelated(self):
        p = self.provider()
        self.assertEqual(p.prefetch("thanks"), "")
        self.assertIsNone(p.recall_status())
        self.assertEqual(p.prefetch("tell me a joke about penguins"), "")

    def test_search_tool(self):
        p = self.provider()
        self.assertEqual([s["name"] for s in p.get_tool_schemas()], ["memory_bridge_search"])
        out = json.loads(p.handle_tool_call("memory_bridge_search", {"query": "WezTerm config", "full": True}))
        self.assertEqual(out["results"][0]["app"], "Codex")
        self.assertIn("wezterm.lua", out["results"][0]["text"])
        self.assertIn("error", json.loads(p.handle_tool_call("memory_bridge_search", {"query": " "})))

    def test_read_only(self):
        p = self.provider()
        before = {f: f.read_text(encoding="utf-8") for fs in self.t.files.values() for f in fs}
        p.prefetch("Clash Verge TUN")
        p.sync_turn("Clash Verge TUN", "noted")
        self.assertEqual(before, {f: f.read_text(encoding="utf-8") for f in before})

    def test_registers_one_provider(self):
        got = []

        class Ctx:
            def register_memory_provider(self, provider):
                got.append(provider)

        self.mod.register(Ctx())
        self.assertEqual([g.name for g in got], ["memory-bridge"])


if __name__ == "__main__":
    unittest.main()
