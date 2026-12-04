"""Tests for the CodeBuddy provider's Hermes-independent helpers (providers/codebuddy/cb_util.py)."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("cb_util", ROOT / "providers" / "codebuddy" / "cb_util.py")
cb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cb)


class EffortTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(cb.normalize_effort("MAX"), "max")
        self.assertEqual(cb.normalize_effort("minimal"), "low")
        self.assertEqual(cb.normalize_effort("none"), "low")
        self.assertEqual(cb.normalize_effort("ultra"), "max")
        self.assertIsNone(cb.normalize_effort(""))
        self.assertIsNone(cb.normalize_effort("turbo"))

    def test_reasoning_config(self):
        with mock.patch.dict(os.environ, {"CODEBUDDY_EFFORT": ""}):
            self.assertEqual(cb.effort_from_reasoning_config(None), "max")
            self.assertEqual(cb.effort_from_reasoning_config({"effort": "high"}), "high")
            self.assertEqual(cb.effort_from_reasoning_config({"enabled": False, "effort": "max"}), "low")
            self.assertEqual(cb.effort_from_reasoning_config({"effort": "bogus"}), "max")
        with mock.patch.dict(os.environ, {"CODEBUDDY_EFFORT": "high"}):
            self.assertEqual(cb.effort_from_reasoning_config(None), "high")

    def test_clamp(self):
        ds = ["low", "high", "max"]
        self.assertEqual(cb.clamp_effort("max", ds), "max")
        self.assertEqual(cb.clamp_effort("xhigh", ds), "high")
        self.assertEqual(cb.clamp_effort("medium", ds), "low")
        self.assertEqual(cb.clamp_effort("low", ["high"]), "high")
        self.assertEqual(cb.clamp_effort("max", ["low", "medium", "high", "xhigh"]), "xhigh")
        self.assertIsNone(cb.clamp_effort("max", []))

    def test_model_effort_options(self):
        session = {"models": {"availableModels": [
            {"modelId": "hy4std", "_meta": {"effortOptions": [{"value": "high"}]}},
            {"modelId": "deepseek-v4.1-flash", "_meta": {"effortOptions": [{"value": "low"}, {"value": "max"}]}}]}}
        self.assertEqual(cb.model_effort_options(session, "deepseek-v4.1-flash"), ["low", "max"])
        self.assertEqual(cb.model_effort_options(session, "nope"), [])
        self.assertEqual(cb.model_effort_options({}, "x"), [])


class TableTests(unittest.TestCase):
    SESSION = {"models": {"availableModels": [
        {"modelId": "hy4std", "name": "Hy4", "_meta": {"effortOptions": [{"value": "high"}]}},
        {"modelId": "deepseek-v4.1-flash", "name": "DeepSeek-V4.1-Flash",
         "_meta": {"effortOptions": [{"value": "max"}, {"value": "low"}, {"value": "high"}]}},
        {"modelId": "plain", "name": "Plain"}]}}

    def test_efforts_table_in_ladder_order(self):
        t = cb.efforts_table(self.SESSION)
        self.assertEqual(t["deepseek-v4.1-flash"], {"name": "DeepSeek-V4.1-Flash", "efforts": ["low", "high", "max"]})
        self.assertEqual(t["hy4std"]["efforts"], ["high"])
        self.assertEqual(t["plain"]["efforts"], [])

    def test_save_load_roundtrip_and_no_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c" / "t.json"
            t = cb.efforts_table(self.SESSION)
            self.assertTrue(cb.save_table(t, path))
            self.assertEqual(cb.load_table(path), t)
            self.assertFalse(cb.save_table(t, path))
            self.assertFalse(cb.save_table({}, path))
            self.assertEqual(cb.load_table(Path(d) / "missing.json"), {})

    def test_norm_key_matches_id_and_name(self):
        self.assertEqual(cb.norm_key("DeepSeek-V4.1-Flash"), cb.norm_key("deepseek-v4.1-flash"))
        self.assertEqual(cb.norm_key("GLM-5.3 Flash"), "glm53flash")


class LaunchTests(unittest.TestCase):
    def test_npm_shim_runs_node_with_script(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"CODEBUDDY_COMMAND": ""}):
            shim = Path(d) / "codebuddy.cmd"
            shim.write_text("@echo off")
            script = Path(d) / cb.NPM_SCRIPT
            script.parent.mkdir(parents=True)
            script.write_text("")
            which = lambda name: str(shim) if name == "codebuddy" else ("C:/node/node.exe" if name == "node" else None)
            exe, lead = cb.resolve_launch("codebuddy", which=which)
            self.assertEqual(exe, "C:/node/node.exe")
            self.assertEqual(lead, [str(script)])

    def test_native_binary_used_as_is(self):
        with mock.patch.dict(os.environ, {"CODEBUDDY_COMMAND": ""}):
            exe, lead = cb.resolve_launch("codebuddy", which=lambda n: "/usr/local/bin/codebuddy.exe")
            self.assertEqual((exe, lead), ("/usr/local/bin/codebuddy.exe", []))

    def test_env_override_wins(self):
        with mock.patch.dict(os.environ, {"CODEBUDDY_COMMAND": "/opt/cb/cb.exe"}):
            exe, _ = cb.resolve_launch("codebuddy", which=lambda n: n)
            self.assertEqual(exe, "/opt/cb/cb.exe")


if __name__ == "__main__":
    unittest.main()


class DsmlTests(unittest.TestCase):
    B = "\uff5cDSML\uff5c"

    def sample(self, bar):
        return ("Let me read it.\n<{b}function_calls>\n<{b}invoke name=\"read_file\">\n"
                "<{b}parameter name=\"path\" string=\"true\">E:\\alice\\\u6587\u6863\\a.pdf</{b}parameter>\n"
                "<{b}parameter name=\"limit\" string=\"false\">5</{b}parameter>\n"
                "</{b}invoke>\n</{b}function_calls>").format(b=bar)

    def test_converts_to_tool_call(self):
        import json, re
        out = cb.dsml_to_tool_calls(self.sample(self.B))
        self.assertTrue(out.startswith("Let me read it."))
        body = re.search(r"<tool_call>(\{.*\})</tool_call>", out, re.S).group(1)
        fn = json.loads(body)["function"]
        self.assertEqual(fn["name"], "read_file")
        self.assertEqual(json.loads(fn["arguments"]), {"path": "E:\\alice\\\u6587\u6863\\a.pdf", "limit": 5})

    def test_doubled_and_ascii_bars(self):
        ref = cb.dsml_to_tool_calls(self.sample(self.B))
        self.assertEqual(cb.dsml_to_tool_calls(self.sample("\uff5c\uff5cDSML\uff5c\uff5c")), ref)
        self.assertEqual(cb.dsml_to_tool_calls(self.sample("|DSML|")), ref)

    def test_spaced_tags_seen_live(self):
        # exact shape DeepSeek V4.1 Flash produced in Hermes Desktop (2026-12-04)
        b = "\uff5cDSML\uff5c"
        live = (f'<{b} calls>\n<{b} invoke name="read_file">\n'
                f'<{b} parameter name="path" string="true">E:/alice/a.pdf</{b} parameter>\n'
                f'</{b} invoke>\n</{b} calls>')
        out = cb.dsml_to_tool_calls(live)
        self.assertNotIn("DSML", out)
        self.assertTrue(out.startswith("<tool_call>") and out.endswith("</tool_call>"))
        self.assertIn('read_file', out)

    def test_plain_text_untouched(self):
        self.assertEqual(cb.dsml_to_tool_calls("no tools here"), "no tools here")


class BridgeTests(unittest.TestCase):
    MESSAGES = [
        {"role": "system", "content": "be useful"},
        {"role": "user", "content": "translate"},
        {"role": "assistant", "content": "Checking.", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{\"command\": \"ls\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "{\"output\": \"a b\"}"},
    ]

    def test_transcript_keeps_own_calls_and_tags_results(self):
        p = cb.build_prompt(self.MESSAGES, ["HEAD"])
        self.assertTrue(p.startswith("HEAD"))
        self.assertIn('<tool_call>{"id": "c1", "type": "function", "function": {"name": "terminal"', p)
        self.assertIn('<tool_result id="c1" name="terminal">', p)
        self.assertNotIn("\nTool:\n", p)
        self.assertIn("Never write <tool_result>", p)

    def test_problems_seen_live(self):
        # 2026-12-04 COMP2119 run, deepseek-v4.1-flash subagents
        announce = "I'll set up an efficient workflow. First, let me dump compact unit lists and check openlist status."
        fake = ('Tool: {"command": "cd D:/x && ls pages"} Assistant: I\'ll check the pages. '
                'Tool: {"image_url": "D:/x/p1.png"}')
        fake2 = '<tool>\n</tool>\n\nTool:\n{"status": "success", "output": "===p039 slide 39"}'
        restart = "Restarting cleanly with a more robust inspection path (the previous output pipeline was garbling long prints)."
        for text in (announce, fake, fake2, restart, ""):
            self.assertIsNotNone(cb.bridge_problem(text, has_tools=True), text)

    def test_real_answers_pass(self):
        final = "All 6 PDFs are done: out.pdf written for each, 0 missing units, 3 formula fixes."
        self.assertIsNone(cb.bridge_problem(final, has_tools=True))
        self.assertIsNone(cb.bridge_problem("Shall I continue with Lec03? Let me know.?", has_tools=True))
        self.assertIsNone(cb.bridge_problem('Let me read it.<tool_call>{"x":1}</tool_call>', has_tools=True))
        self.assertIsNone(cb.bridge_problem("I'll do it later", has_tools=False))

    def test_cut_after_first_call(self):
        text = ('Reading.\n<tool_call>{"a":1}</tool_call>\nTool: {"fake": true}\nAssistant: done '
                '<tool_call>{"b":2}</tool_call>')
        self.assertEqual(cb.cut_fake_transcript(text), 'Reading.\n<tool_call>{"a":1}</tool_call>')
        self.assertEqual(cb.cut_fake_transcript("plain answer"), "plain answer")

    def test_retry_prompt(self):
        r = cb.retry_prompt("P", "I'll do it", "announced a next step")
        self.assertTrue(r.startswith("P\n\n"))
        self.assertIn("announced a next step", r)


class RepairTests(unittest.TestCase):
    def test_windows_path_and_bare_shape(self):
        import json
        bad = r'<tool_call>{"name": "read_file", "arguments": {"path": "C:\Users\alice\a.json"}}</tool_call>'
        out = cb.repair_tool_calls("Reading. " + bad)
        body = json.loads(out.split("<tool_call>")[1].split("</tool_call>")[0])
        self.assertEqual(body["function"]["name"], "read_file")
        self.assertEqual(json.loads(body["function"]["arguments"]), {"path": r"C:\Users\alice\a.json"})

    def test_good_and_hopeless_blocks(self):
        good = '<tool_call>{"id": "x", "type": "function", "function": {"name": "t", "arguments": "{}"}}</tool_call>'
        self.assertIn('"name": "t"', cb.repair_tool_calls(good))
        self.assertEqual(cb.repair_tool_calls("<tool_call>not json</tool_call>"), "<tool_call>not json</tool_call>")
        self.assertEqual(cb.repair_tool_calls("plain"), "plain")
