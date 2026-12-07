"""Unit tests for hermes-kit (stdlib unittest; run: python -m unittest discover -s tests)."""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_package():
    """Import the plugin dir as package `hermes_kit` (Hermes imports it as a package too)."""
    spec = importlib.util.spec_from_file_location(
        "hermes_kit", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hermes_kit"] = mod
    spec.loader.exec_module(mod)
    return mod


pk = _load_package()
guard = importlib.import_module("hermes_kit.guard")
chrome_cdp = importlib.import_module("hermes_kit.chrome_cdp")


class GuardCommandTests(unittest.TestCase):
    def test_plain_commands_pass(self):
        for cmd in ["git status", "dir", "python -c 'print(1)'", "pip list", "npm run build", "git pull"]:
            self.assertIsNone(guard.decide("terminal", {"command": cmd}), cmd)

    def test_installs_downloads_persistence_publish_need_approval(self):
        cases = {
            "pip install requests": "package install",
            "py -m pip install x": "package install",
            "npm i -g foo": "package install",
            "winget install Git.Git": "package install",
            "curl -L https://x/y.zip -o y.zip": "download",
            "Invoke-WebRequest https://x -OutFile a.exe": "download",
            "schtasks /create /tn x /tr y": "persistence",
            "reg add HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run /v x": "persistence",
            "git push origin main": "publish",
            "gh pr create --fill": "publish",
        }
        for cmd, kind in cases.items():
            d = guard.decide("terminal", {"command": cmd})
            self.assertIsNotNone(d, cmd)
            self.assertEqual(d["action"], "approve", cmd)
            self.assertIn(kind, d["message"], cmd)
            self.assertTrue(d["rule_key"].startswith("hermes-kit:"), cmd)

    def test_agent_marker_no_longer_self_approves(self):
        d = guard.decide("terminal", {"command": "pip install x  # user-approved"})
        self.assertEqual(d["action"], "approve")

    def test_multiline_and_other_tools(self):
        self.assertIsNotNone(guard.decide("terminal", {"command": "echo hi\npip install x\necho done"}))
        self.assertIsNotNone(guard.decide("execute_code", {"code": "import os\nos.system('git push')"}))
        self.assertIsNotNone(guard.decide("process_manage", {"action": "write", "data": "npm install left-pad\n"}))
        self.assertIsNone(guard.decide("read_file", {"path": "pip install.txt"}))

    def test_rule_key_is_per_command(self):
        a = guard.decide("terminal", {"command": "pip install a"})["rule_key"]
        b = guard.decide("terminal", {"command": "pip install b"})["rule_key"]
        self.assertNotEqual(a, b)
        self.assertEqual(a, guard.decide("terminal", {"command": "pip install a"})["rule_key"])


class GuardMailTests(unittest.TestCase):
    def test_send_tools_need_approval_with_details(self):
        d = guard.decide("mcp__gmail_work__send_message",
                         {"to": "a@example.com", "subject": "Hi", "body": "x"})
        self.assertEqual(d["action"], "approve")
        self.assertIn("a@example.com", d["message"])
        self.assertIn("Hi", d["message"])
        for t in ["mcp__x__send_email", "mcp__x__reply", "mcp__x__forward", "mcp__x__send_draft", "mcp__x__reply_all"]:
            self.assertIsNotNone(guard.decide(t, {"draft_id": "r1"}), t)

    def test_read_and_draft_tools_pass(self):
        for t in ["mcp__gmail_work__search_threads", "mcp__gmail_work__get_thread",
                  "mcp__gmail_work__create_draft", "send_message"]:
            self.assertIsNone(guard.decide(t, {"to": "a@example.com"}), t)

    def test_distinct_messages_get_distinct_keys(self):
        a = guard.decide("mcp__g__send_message", {"to": "a@x", "subject": "1", "body": "x"})["rule_key"]
        b = guard.decide("mcp__g__send_message", {"to": "a@x", "subject": "1", "body": "y"})["rule_key"]
        self.assertNotEqual(a, b)
        self.assertEqual(a, guard.decide("mcp__g__send_message", {"body": "x", "subject": "1", "to": "a@x"})["rule_key"])


class HookWiringTests(unittest.TestCase):
    def test_register_wires_pre_tool_call_and_never_raises(self):
        hooks = {}
        ctx = types.SimpleNamespace(register_hook=lambda name, cb, **kw: hooks.setdefault(name, cb))
        pk.register(ctx)
        cb = hooks["pre_tool_call"]
        self.assertEqual(cb(tool_name="terminal", args={"command": "pip install x"}, task_id="t")["action"], "approve")
        self.assertIsNone(cb(tool_name="terminal", args={"command": "git status"}))
        self.assertIsNone(cb(tool_name="terminal", args=None))
        # browser tool with no Hermes runtime available: sync must swallow the ImportError
        self.assertIsNone(cb(tool_name="browser_exec", args={"code": "x"}))

    def _hook(self, settings):
        hooks = {}
        ctx = types.SimpleNamespace(register_hook=lambda name, cb, **kw: hooks.setdefault(name, cb),
                                    get_config=lambda key, default=None: settings.get(key, default))
        pk.register(ctx)
        return hooks["pre_tool_call"]

    def test_live_chrome_is_opt_in(self):
        seen = []
        orig = chrome_cdp.sync
        chrome_cdp.sync = lambda enabled: seen.append(enabled)
        try:
            cb = self._hook({})
            cb(tool_name="browser_exec", args={"code": "1"})
            self._hook({"live_chrome": True})(tool_name="browser_exec", args={})
        finally:
            chrome_cdp.sync = orig
        self.assertEqual(seen, [False, False, True, True])  # load + call, unset then on

    def test_browser_cdp_blocked_only_with_live_chrome(self):
        orig = chrome_cdp.sync
        chrome_cdp.sync = lambda enabled: None
        try:
            on = self._hook({"live_chrome": True})
            res = on(tool_name="browser_cdp", args={"method": "Target.getTargets"})
            self.assertEqual(res["action"], "block")
            self.assertIn("browser_exec", res["message"])
            self.assertIsNone(on(tool_name="browser_exec", args={"code": "1"}))
            self.assertIsNone(self._hook({})(tool_name="browser_cdp", args={"method": "Target.getTargets"}))
        finally:
            chrome_cdp.sync = orig

    def test_settings_switch_off_single_categories(self):
        cb = self._hook({"guard_installs": False, "guard_mail": False})
        self.assertIsNone(cb(tool_name="terminal", args={"command": "pip install x"}))
        self.assertIsNone(cb(tool_name="mcp__g__send_message", args={"to": "a@x"}))
        # the others stay on
        self.assertEqual(cb(tool_name="terminal", args={"command": "git push"})["action"], "approve")
        self.assertEqual(cb(tool_name="terminal", args={"command": "wget http://x/y"})["action"], "approve")

    def test_non_bool_setting_falls_back_to_guarded(self):
        cb = self._hook({"guard_installs": "no", "guard_publish": None})
        self.assertEqual(cb(tool_name="terminal", args={"command": "pip install x"})["action"], "approve")
        self.assertEqual(cb(tool_name="terminal", args={"command": "git push"})["action"], "approve")

    def test_settings_match_manifest(self):
        import yaml
        schema = yaml.safe_load((Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8"))["config_schema"]
        for key in [*guard.SETTING_KINDS, "codebuddy_credits", "subagent_models"]:  # the guard is on out of the box
            self.assertIn(key, schema)
            self.assertIs(schema[key]["default"], True)
        for key in ["live_chrome", "agy_sync"]:  # reaching into the user's Chrome / a background task: opt-in
            self.assertIs(schema[key]["default"], False)
        self.assertEqual(schema["workbuddy_api_key"]["type"], "secret")  # never written to config.yaml
        self.assertEqual(set(guard.SETTING_KINDS.values()) - {"mail"}, {k for k, _ in guard.RULES})


class ChromeEndpointTests(unittest.TestCase):
    def _port_file(self, text):
        d = tempfile.mkdtemp()
        p = Path(d) / "DevToolsActivePort"
        p.write_text(text, encoding="utf-8")
        return p

    def test_reads_valid_file(self):
        p = self._port_file("9222\n/devtools/browser/c8e92e55-b774-47a8-9fc2-00d9b507ea7b\n")
        self.assertEqual(chrome_cdp.read_endpoint(p),
                         "ws://127.0.0.1:9222/devtools/browser/c8e92e55-b774-47a8-9fc2-00d9b507ea7b")

    def test_rejects_bad_files(self):
        for text in ["", "abc\n/devtools/browser/x", "9222\n/evil", "70000\n/devtools/browser/abc",
                     "9222\n/devtools/browser/../x"]:
            self.assertIsNone(chrome_cdp.read_endpoint(self._port_file(text)), text)
        self.assertIsNone(chrome_cdp.read_endpoint(Path(tempfile.mkdtemp()) / "missing"))


class FakeRuntime:
    """Stands in for Hermes' live-override setter and profile reaper."""
    def __init__(self, live=""):
        self.live, self.calls = live, []

    def get(self):
        return self.live

    def set(self, url):
        self.calls.append(("set", url))
        self.live = url or ""

    def reap(self):
        self.calls.append(("reap",))


class ChromeSyncTests(unittest.TestCase):
    def setUp(self):
        chrome_cdp._owned = None

    def test_connects_with_reap_set_reap(self):
        rt = FakeRuntime()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        self.assertEqual(rt.calls, [("reap",), ("set", "ws://127.0.0.1:9222/devtools/browser/a"), ("reap",)])

    def test_no_change_no_reap(self):
        rt = FakeRuntime()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        rt.calls.clear()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        self.assertEqual(rt.calls, [])

    def test_rotation_after_chrome_restart(self):
        rt = FakeRuntime()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/b", rt.get, rt.set, rt.reap)
        self.assertEqual(rt.live, "ws://127.0.0.1:9222/devtools/browser/b")

    def test_switch_off_clears_only_our_override(self):
        rt = FakeRuntime()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        chrome_cdp.sync_with(None, rt.get, rt.set, rt.reap)
        self.assertEqual(rt.live, "")
        self.assertIsNone(chrome_cdp._owned)

    def test_respects_user_explicit_connection(self):
        rt = FakeRuntime(live="ws://10.0.0.5:9222/devtools/browser/other")
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        chrome_cdp.sync_with(None, rt.get, rt.set, rt.reap)
        self.assertEqual(rt.calls, [])

    def test_respects_user_disconnect(self):
        rt = FakeRuntime()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        rt.live = ""  # user ran /browser disconnect
        rt.calls.clear()
        chrome_cdp.sync_with("ws://127.0.0.1:9222/devtools/browser/a", rt.get, rt.set, rt.reap)
        self.assertEqual(rt.calls, [])


if __name__ == "__main__":
    unittest.main()
