"""Tests for model_pick.py (subagent model names) and delegation_backend.route (no Hermes needed)."""
import importlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hermes_kit import pk  # noqa: E402  (loads the plugin as package hermes_kit)

mp = importlib.import_module("hermes_kit.model_pick")
db = importlib.import_module("hermes_kit.delegation_backend")

CATALOG = [
    ("antigravity-oauth", ["gemini-4-hydrogen"]),
    ("nous", ["anthropic/claude-opus-5.5", "anthropic/claude-sonnet-5.5", "openai/gpt-6.2-astra", "deepseek/deepseek-v4"]),
    ("codebuddy", ["deepseek-v4.1-flash", "glm-5.3", "kimi-k3.1-pro", "hy4std", "minimax-m4", "glm-5.4"]),
    ("anthropic", ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5"]),
]


class ResolveTests(unittest.TestCase):
    def r(self, name, **kw):
        return mp.resolve(name, CATALOG, **kw)

    def test_aliases(self):
        self.assertEqual(self.r("DeepSeek"), ("codebuddy", "deepseek-v4.1-flash"))
        self.assertEqual(self.r("gemini"), ("antigravity-oauth", "gemini-4-hydrogen"))
        self.assertEqual(self.r("混元"), ("codebuddy", "hy4std"))

    def test_names_as_said(self):
        self.assertEqual(self.r("GLM 5.4"), ("codebuddy", "glm-5.4"))
        self.assertEqual(self.r("glm"), ("codebuddy", "glm-5.3"))  # catalog order = provider's default first
        self.assertEqual(self.r("Kimi"), ("codebuddy", "kimi-k3.1-pro"))
        self.assertEqual(self.r("minimax"), ("codebuddy", "minimax-m4"))
        self.assertEqual(self.r("deepseek v4.1"), ("codebuddy", "deepseek-v4.1-flash"))

    def test_preference_puts_paid_plans_first(self):
        self.assertEqual(self.r("claude opus"), ("anthropic", "claude-opus-5-5"))
        self.assertEqual(self.r("gpt 6.2 astra"), ("nous", "openai/gpt-6.2-astra"))

    def test_exact_id_with_slash(self):
        self.assertEqual(self.r("anthropic/claude-opus-5.5"), ("nous", "anthropic/claude-opus-5.5"))

    def test_explicit_provider(self):
        self.assertEqual(self.r("codebuddy:glm-5.3"), ("codebuddy", "glm-5.3"))
        self.assertEqual(self.r("cbc:kimi"), ("codebuddy", "kimi-k3.1-pro"))
        self.assertEqual(self.r("deepseek on nous"), ("nous", "deepseek/deepseek-v4"))
        self.assertEqual(self.r("nous:claude opus"), ("nous", "anthropic/claude-opus-5.5"))
        with self.assertRaises(mp.NoSuchModel):
            self.r("codebuddy:llama")

    def test_workbuddy_pool_wins_same_plan(self):
        cat = [("workbuddy", ["deepseek-v4.1-flash", "glm-5.4", "hy4std"]), *CATALOG]
        r = lambda name: mp.resolve(name, cat)  # noqa: E731
        self.assertEqual(r("deepseek"), ("workbuddy", "deepseek-v4.1-flash"))
        self.assertEqual(r("GLM 5.4"), ("workbuddy", "glm-5.4"))
        self.assertEqual(r("codebuddy:glm-5.4"), ("codebuddy", "glm-5.4"))  # named provider stays
        self.assertEqual(r("wb:hy4std"), ("workbuddy", "hy4std"))

    def test_settings_aliases_and_prefer(self):
        self.assertEqual(self.r("ds", aliases={"ds": "nous:deepseek/deepseek-v4"}), ("nous", "deepseek/deepseek-v4"))
        self.assertEqual(self.r("claude opus", prefer=["nous"]), ("nous", "anthropic/claude-opus-5.5"))

    def test_unknown_lists_choices(self):
        with self.assertRaises(mp.NoSuchModel) as cm:
            self.r("llama 9")
        self.assertIn("deepseek-v4.1-flash", str(cm.exception))
        with self.assertRaises(mp.NoSuchModel):
            self.r("  ")


class RouteTests(unittest.TestCase):
    CONFIG = {"backend": "pick-model", "model": "", "provider": "", "max_iterations": 250,
              "reasoning_effort": "", "service_tier": "fast", "request_overrides": {}}

    def route(self, task, settings=None):
        return db.route(task, self.CONFIG, settings or {}, load_catalog=lambda: CATALOG)

    def test_no_name_is_default_routing(self):
        out = self.route({"goal": "x"})
        self.assertNotIn("service_tier", out)
        self.assertEqual(out["provider"], "")
        self.assertEqual(self.route({"goal": "x", "subagent_effort": "low"})["reasoning_effort"], "low")

    def test_named_model(self):
        out = self.route({"goal": "x", "subagent_model": "deepseek", "subagent_effort": "high"})
        self.assertEqual((out["provider"], out["model"], out["reasoning_effort"]),
                         ("codebuddy", "deepseek-v4.1-flash", "high"))
        self.assertIn("deepseek", out["label"])
        self.assertNotIn("max_iterations", out)

    def test_fallback_from_settings(self):
        out = self.route({"subagent_model": "glm"}, {"fallback_providers": [{"provider": "antigravity-oauth"}]})
        self.assertEqual(out["fallback_providers"], [{"provider": "antigravity-oauth"}])

    def test_unknown_raises(self):
        with self.assertRaises(mp.NoSuchModel):
            self.route({"subagent_model": "llama 9"})

    def test_schema_names_not_reserved(self):
        reserved = {"goal", "context", "index", "output_schema", "images", "group", "role", "toolsets",
                    "acp_command", "acp_args", "provider", "model", "base_url", "api_key", "api_mode"}
        self.assertFalse(reserved & set(db.PARAMETERS))


if __name__ == "__main__":
    unittest.main()
