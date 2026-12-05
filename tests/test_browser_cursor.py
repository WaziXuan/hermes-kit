"""browser_cursor: the agent_helpers.py block and the cdp wrapper (stdlib unittest)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("browser_cursor", ROOT / "browser_cursor.py")
bc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bc)


class WorkspaceBlockTests(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp())
        self.file = self.ws / "agent_helpers.py"

    def test_adds_to_empty_workspace_and_is_idempotent(self):
        bc.ensure_in(self.ws, True, "C:/x/browser_cursor.py")
        first = self.file.read_text(encoding="utf-8")
        self.assertTrue(first.startswith(bc.MARK_START))
        self.assertIn("'C:/x/browser_cursor.py'", first)
        bc.ensure_in(self.ws, True, "C:/x/browser_cursor.py")
        self.assertEqual(self.file.read_text(encoding="utf-8"), first)

    def test_keeps_agent_code_and_removes_cleanly(self):
        self.file.write_text("def mine():\n    return 1", encoding="utf-8")
        bc.ensure_in(self.ws, True, "p.py")
        text = self.file.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("def mine():\n    return 1\n\n" + bc.MARK_START))
        bc.ensure_in(self.ws, True, "p.py")
        self.assertEqual(self.file.read_text(encoding="utf-8"), text)
        bc.ensure_in(self.ws, False)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "def mine():\n    return 1\n")

    def test_stale_path_is_replaced_and_off_deletes_our_only_file(self):
        bc.ensure_in(self.ws, True, "old.py")
        bc.ensure_in(self.ws, True, "new.py")
        text = self.file.read_text(encoding="utf-8")
        self.assertIn("'new.py'", text)
        self.assertNotIn("old.py", text)
        self.assertEqual(text.count(bc.MARK_START), 1)
        bc.ensure_in(self.ws, False)
        self.assertFalse(self.file.exists())

    def test_off_without_file_does_nothing(self):
        bc.ensure_in(self.ws, False)
        self.assertFalse(self.file.exists())

    def test_stub_compiles_and_survives_missing_module(self):
        code = bc.stub(str(self.ws / "missing.py"))
        ns = {}
        exec(compile(code, "agent_helpers.py", "exec"), ns)  # load failure is swallowed
        self.assertNotIn("cdp", ns)

    def test_ensure_outside_hermes_never_raises(self):
        bc.ensure("task", True)


class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def cdp(method, session_id=None, _response_timeout=30, **params):
            self.calls.append((method, session_id, params))
            if method == "Runtime.evaluate":
                return {"result": {"type": "object", "value": [1, 2]}}
            return {"ok": method}

        self.orig = cdp

    def test_press_draws_cursor_first_and_release_passes_through(self):
        w = bc.make_wrapper(self.orig, ms=0)
        w("Input.dispatchMouseEvent", type="mousePressed", x=10, y=20, button="left", clickCount=1)
        w("Input.dispatchMouseEvent", type="mouseReleased", x=10, y=20, button="left", clickCount=1)
        methods = [c[0] for c in self.calls]
        self.assertEqual(methods, ["Runtime.evaluate", "Input.dispatchMouseEvent", "Input.dispatchMouseEvent"])
        arg = json.loads(self.calls[0][2]["expression"].rsplit("})(", 1)[1].rstrip().rstrip(")"))
        self.assertEqual((arg["op"], arg["x"], arg["y"]), ("press", 10, 20))
        self.assertTrue(self.calls[0][2]["awaitPromise"])

    def test_session_id_is_forwarded_positional_or_keyword(self):
        w = bc.make_wrapper(self.orig, ms=0)
        w("Input.dispatchMouseEvent", "S1", type="mouseWheel", x=1, y=1, deltaY=-100)
        w("Input.dispatchMouseEvent", session_id="S2", type="mouseMoved", x=1, y=1)
        self.assertEqual([c[1] for c in self.calls if c[0] == "Runtime.evaluate"], ["S1", "S2"])

    def test_screenshot_hides_then_shows_even_on_error(self):
        def failing(method, session_id=None, **params):
            self.calls.append((method, params.get("expression", "")))
            if method == "Page.captureScreenshot":
                raise RuntimeError("boom")
            return {}
        w = bc.make_wrapper(failing, ms=0)
        with self.assertRaises(RuntimeError):
            w("Page.captureScreenshot", format="png")
        self.assertEqual([c[0] for c in self.calls], ["Runtime.evaluate", "Page.captureScreenshot", "Runtime.evaluate"])
        self.assertIn('"op": "hide"', self.calls[0][1])
        self.assertIn('"op": "show"', self.calls[2][1])

    def test_overlay_failure_never_blocks_the_click(self):
        def flaky(method, session_id=None, **params):
            if method == "Runtime.evaluate":
                raise RuntimeError("page gone")
            self.calls.append(method)
            return "done"
        w = bc.make_wrapper(flaky, ms=0)
        self.assertEqual(w("Input.dispatchMouseEvent", type="mousePressed", x=1, y=1), "done")
        self.assertEqual(self.calls, ["Input.dispatchMouseEvent"])

    def test_other_methods_untouched_and_no_double_wrap(self):
        w = bc.make_wrapper(self.orig, ms=0)
        self.assertIs(bc.make_wrapper(w), w)
        self.assertEqual(w("Page.navigate", url="https://example.com"), {"ok": "Page.navigate"})
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
