"""btw_snapshot: /btw keeps finished tool rounds of a running turn (stdlib unittest)."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("btw_snapshot", ROOT / "btw_snapshot.py")
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)


def hermes_trim(history):
    """Hermes v0.23.5 agent.side_question.trim_snapshot_for_fork, verbatim logic."""
    msgs = list(history or [])
    while msgs:
        last = msgs[-1]
        if isinstance(last, dict) and last.get("role") == "assistant" and not last.get("tool_calls"):
            break
        msgs.pop()
    return msgs


U = {"role": "user", "content": "set up the proxy"}


def call(*ids):
    return {"role": "assistant", "content": "", "tool_calls": [{"id": i, "type": "function"} for i in ids]}


def res(i):
    return {"role": "tool", "tool_call_id": i, "content": f"result {i}"}


class TrimTests(unittest.TestCase):
    def trim(self, history):
        return bs.trim_keeping_progress(history, hermes_trim)

    def test_running_first_turn_keeps_finished_rounds(self):
        history = [U, call("a"), res("a"), call("b", "c"), res("b"), res("c"), call("d")]  # d in flight
        out = self.trim(history)
        self.assertEqual(hermes_trim(history), [])  # what Hermes alone sends: nothing
        self.assertEqual(out[:6], history[:6])
        self.assertEqual(out[6], {"role": "assistant", "content": bs.IN_PROGRESS_NOTE})
        self.assertEqual(len(out), 7)

    def test_half_resolved_parallel_round_is_cut_before_it(self):
        history = [U, call("a"), res("a"), call("b", "c"), res("b")]
        out = self.trim(history)
        self.assertEqual(out[:3], history[:3])
        self.assertEqual(out[3]["content"], bs.IN_PROGRESS_NOTE)
        self.assertEqual(len(out), 4)

    def test_clean_history_is_left_to_hermes(self):
        done = [U, call("a"), res("a"), {"role": "assistant", "content": "done"}]
        self.assertEqual(self.trim(done), done)
        self.assertEqual(self.trim(done + [{"role": "user", "content": "next"}]), done)

    def test_later_turn_running_extends_past_last_reply(self):
        done = [U, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "more"}]
        history = done + [call("x"), res("x"), call("y")]
        out = self.trim(history)
        self.assertEqual(out[:5], history[:5])
        self.assertEqual(out[-1]["content"], bs.IN_PROGRESS_NOTE)

    def test_nothing_finished_yet(self):
        self.assertEqual(self.trim([U]), [])
        self.assertEqual(self.trim([U, call("a")]), [])
        self.assertEqual(self.trim([]), [])
        self.assertEqual(self.trim(None), [])

    def test_does_not_mutate_input(self):
        history = [U, call("a"), res("a")]
        copy = [dict(m) for m in history]
        self.trim(history)
        self.assertEqual(history, copy)


class InstallTests(unittest.TestCase):
    def test_patches_module_once_and_falls_back_on_error(self):
        agent = types.ModuleType("agent")
        sq = types.ModuleType("agent.side_question")
        sq.trim_snapshot_for_fork = hermes_trim
        agent.side_question = sq
        sys.modules.update({"agent": agent, "agent.side_question": sq})
        try:
            self.assertTrue(bs.install())
            patched = sq.trim_snapshot_for_fork
            self.assertTrue(patched._hermes_kit)
            self.assertTrue(bs.install())
            self.assertIs(sq.trim_snapshot_for_fork, patched)
            self.assertEqual(len(patched([U, call("a"), res("a")])), 4)
            self.assertEqual(patched([U, 42, {"role": "assistant", "content": "x"}]),
                             [U, 42, {"role": "assistant", "content": "x"}])
        finally:
            sys.modules.pop("agent.side_question", None)
            sys.modules.pop("agent", None)

    def test_outside_hermes(self):
        sys.modules.pop("agent", None)
        self.assertFalse(bs.install())


if __name__ == "__main__":
    unittest.main()
