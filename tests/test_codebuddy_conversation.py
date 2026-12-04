import importlib.util
import json
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PROVIDER = ROOT / "providers" / "codebuddy"
MODEL = "deepseek-v4.1-flash"
TOOL = {"type": "function", "function": {"name": "read_file", "parameters": {}}}


class Wire:
    def __init__(self, owner):
        self.owner = owner
        self.session = {"sessionId": f"acp-{len(owner.wires)}"}
        self.prompts = []
        self.alive = True
        self.closed = Event()
        self.fail_next = False
        owner.wires.append(self)

    def initialize(self, deadline):
        return self.session

    def request(self, method, params, *, deadline=None, text_parts=None, reasoning_parts=None):
        if method != "session/prompt":
            return {}
        assert params["sessionId"] == self.session["sessionId"]
        if self.fail_next:
            raise BrokenPipeError("fixture disconnected")
        self.prompts.append(params["prompt"][0]["text"])
        text_parts.append(self.owner.answers.pop(0) if self.owner.answers else "OK")
        return {"stopReason": self.owner.stops.pop(0) if self.owner.stops else "end_turn"}

    def close(self):
        self.alive = False
        self.closed.set()


class FakeACPClient:
    def __init__(self, **kwargs):
        self._acp_command = "codebuddy"
        self._acp_args = []
        self.is_closed = False
        self.wires = []
        self.answers = []
        self.stops = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create_chat_completion))

    @contextmanager
    def _session(self, timeout_seconds):
        wire = Wire(self)
        try:
            yield wire.session, wire.request
        finally:
            wire.close()

    def close(self):
        self.is_closed = True
        for wire in self.wires:
            wire.close()


def fixture_extract(text):
    if text.startswith("<tool_call>") and text.endswith("</tool_call>"):
        return [json.loads(text[len("<tool_call>"):-len("</tool_call>")])], ""
    return [], text


def load_provider():
    agent = ModuleType("agent")
    acp = ModuleType("agent.acp_client")
    acp.ACPClient = FakeACPClient
    acp._PROMPT_PREAMBLE = ("Hermes preamble",)
    acp._render_tool_bridge_sections = lambda tools, choice: [repr((tools, choice))]
    acp._effective_timeout = lambda timeout: timeout or 10
    acp._model_selection_request = lambda *args, **kwargs: ("session/set_model", {})
    acp._extract_tool_calls_from_text = fixture_extract
    agent.acp_client = acp
    providers = ModuleType("providers")
    providers.register_provider = lambda profile: None
    base = ModuleType("providers.base")
    base.ProviderProfile = SimpleNamespace
    spec = importlib.util.spec_from_file_location(
        "test_conversation_codebuddy", PROVIDER / "__init__.py", submodule_search_locations=[str(PROVIDER)]
    )
    mod = importlib.util.module_from_spec(spec)
    modules = {spec.name: mod, "agent": agent, "agent.acp_client": acp, "providers": providers, "providers.base": base}
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(mod)
    return mod


def message(role, content):
    return {"role": role, "content": content}


class CodeBuddyConversationTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_provider()
        self.enterContext(patch.object(self.mod.cb_util, "resolve_launch", return_value=("codebuddy", [])))
        self.enterContext(patch.object(self.mod.cb_util, "save_table"))
        self.enterContext(patch.object(self.mod, "CodeBuddyConnection", Wire, create=True))
        self.client = self.mod.CodeBuddyClient()
        self.addCleanup(self.client.close)
        self.first = [message("system", "Follow Hermes policy"), message("user", "Original question")]
        self.follow = [*self.first, message("assistant", "OK"), message("user", "Next question")]

    def ask(self, history, conversation="hermes-a", **kwargs):
        profile = self.mod.codebuddy_profile
        _, extra = profile.build_api_kwargs_extras(session_id=conversation, reasoning_config={"effort": "low"})
        return self.client.chat.completions.create(model=MODEL, messages=history, **{**extra, **kwargs})

    def test_same_conversation_appends_only_new_hermes_messages(self):
        self.ask(self.first)
        reply = self.ask(self.follow)
        self.assertEqual(reply.choices[0].message.content, "OK")
        self.assertEqual(len(self.client.wires), 1)
        wire, = self.client.wires
        first, delta = wire.prompts
        self.assertIn("Original question", first)
        self.assertIn("Next question", delta)
        self.assertNotIn("Original question", delta)
        self.assertNotIn("Follow Hermes policy", delta)

    def test_different_conversation_with_same_history_starts_fresh(self):
        self.ask(self.first)
        self.ask(self.follow, conversation="hermes-b")
        a, b = self.client.wires
        self.assertNotEqual(a.session, b.session)
        self.assertTrue(a.alive)  # conversation A keeps its own idle session
        self.assertIn("Original question", b.prompts[0])

    def test_alternating_conversations_each_keep_their_session(self):
        self.ask(self.first, conversation="hermes-a")
        self.ask(self.first, conversation="hermes-b")
        self.ask(self.follow, conversation="hermes-a")
        self.ask(self.follow, conversation="hermes-b")
        a, b = self.client.wires
        self.assertEqual(len(self.client.wires), 2)
        for wire in (a, b):
            self.assertEqual(len(wire.prompts), 2)
            self.assertNotIn("Original question", wire.prompts[1])

    def test_parallel_subagents_each_reuse_their_session(self):
        import threading
        barrier = threading.Barrier(3)
        errors = []

        def run(conversation):
            try:
                self.ask(self.first, conversation=conversation)
                barrier.wait(timeout=5)  # all first turns done before any follow-up
                self.ask(self.follow, conversation=conversation)
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(f"sub-{i}",)) for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(self.client.wires), 3)
        for wire in self.client.wires:
            self.assertEqual(len(wire.prompts), 2)
            self.assertNotIn("Original question", wire.prompts[1])

    def test_idle_sessions_are_capped(self):
        with patch.object(self.mod, "_ACP_MAX_IDLE", 2):
            for name in ("a", "b", "c"):
                self.ask(self.first, conversation=name)
        a, b, c = self.client.wires
        self.assertFalse(a.alive)  # least recently used goes first
        self.assertTrue(b.alive and c.alive)
        self.ask(self.follow, conversation="a")
        self.assertIn("Original question", self.client.wires[3].prompts[0])

    def test_close_only_ends_own_sessions(self):
        other = self.mod.CodeBuddyClient()
        self.addCleanup(other.close)
        self.ask(self.first)
        other.chat.completions.create(model=MODEL, messages=self.first,
                                      **self.mod.codebuddy_profile.build_api_kwargs_extras(session_id="x")[1])
        other.close()
        self.assertTrue(self.client.wires[0].alive)
        self.assertFalse(other.wires[0].alive)

    def test_auxiliary_without_conversation_stays_one_shot(self):
        self.ask(self.first, conversation=None)
        self.ask(self.follow, conversation=None)
        self.assertEqual(len(self.client.wires), 2)
        self.assertTrue(all(not wire.alive for wire in self.client.wires))

    def test_edited_history_replays_from_fresh_session(self):
        self.ask(self.first)
        changed = [message("system", "Rewritten policy"), *self.follow[1:]]
        self.ask(changed)
        a, b = self.client.wires
        self.assertFalse(a.alive)
        self.assertIn("Rewritten policy", b.prompts[0])
        self.assertIn("Original question", b.prompts[0])

    def test_retry_of_same_input_does_not_continue_hidden_answer(self):
        self.ask(self.first)
        self.ask(self.first)
        a, b = self.client.wires
        self.assertFalse(a.alive)
        self.assertEqual(a.prompts, b.prompts)

    def test_changed_assistant_reply_starts_fresh(self):
        self.ask(self.first)
        edited = [*self.first, message("assistant", "Changed displayed answer"), self.follow[-1]]
        self.ask(edited)
        self.assertIn("Changed displayed answer", self.client.wires[1].prompts[0])

    def test_changed_tool_schema_starts_fresh(self):
        self.ask(self.first, tools=[TOOL])
        self.ask(self.follow, tools=[])
        a, b = self.client.wires
        self.assertFalse(a.alive)
        self.assertIn("Original question", b.prompts[0])

    def test_changed_effort_starts_fresh(self):
        self.ask(self.first)
        self.ask(self.follow, reasoning_effort="high")
        a, b = self.client.wires
        self.assertFalse(a.alive)
        self.assertIn("Original question", b.prompts[0])

    def test_disconnected_continuation_replays_complete_history_once(self):
        self.ask(self.first)
        self.client.wires[0].fail_next = True
        self.ask(self.follow)
        a, b = self.client.wires
        self.assertFalse(a.alive)
        self.assertEqual(len(b.prompts), 1)
        self.assertIn("Original question", b.prompts[0])
        self.assertIn("Next question", b.prompts[0])

    def test_dead_idle_process_is_replaced(self):
        self.ask(self.first)
        self.client.wires[0].close()
        self.ask(self.follow)
        self.assertIn("Original question", self.client.wires[1].prompts[0])

    def test_bridge_retry_drops_rejected_session(self):
        self.client.answers = ["I'll look for it", "OK"]
        self.ask(self.first, tools=[TOOL])
        a, b = self.client.wires
        self.assertFalse(a.alive)
        self.assertIn("rejected draft", b.prompts[0])
        self.ask(self.follow, tools=[TOOL])
        self.assertIn("Original question", self.client.wires[2].prompts[0])

    def test_close_terminates_retained_wire(self):
        self.ask(self.first)
        wire, = self.client.wires
        self.assertTrue(wire.alive)
        self.client.close()
        self.assertFalse(wire.alive)

    def test_idle_connection_expires_without_another_turn(self):
        with patch.object(self.mod, "_ACP_IDLE_SECONDS", 0.1):
            self.ask(self.first)
        prior, = self.client.wires
        self.assertTrue(prior.closed.wait(timeout=3))
        self.ask(self.follow)
        self.assertIn("Original question", self.client.wires[1].prompts[0])

    def test_cancelled_reply_does_not_seed_continuation(self):
        self.client.stops = ["cancelled"]
        self.ask(self.first)
        self.ask(self.follow)
        self.assertEqual(len(self.client.wires), 2)
        self.assertIn("Original question", self.client.wires[1].prompts[0])

    def test_tool_result_continues_without_resending_original_input(self):
        call = {"id": "tool-1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
        self.client.answers = [f"<tool_call>{json.dumps(call)}</tool_call>", "OK"]
        result = self.ask(self.first, tools=[TOOL])
        tool_call = result.choices[0].message.tool_calls[0]
        history = [*self.first, {"role": "assistant", "content": "", "tool_calls": [tool_call]},
                   {"role": "tool", "tool_call_id": "tool-1", "name": "read_file", "content": "File content"}]
        self.ask(history, tools=[TOOL])
        wire, = self.client.wires
        self.assertIn('<tool_result id="tool-1" name="read_file">', wire.prompts[1])
        self.assertIn("File content", wire.prompts[1])
        self.assertNotIn("Original question", wire.prompts[1])
