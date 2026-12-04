"""Tests for pool/wb_pool.py's error classification (stdlib only)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("wb_pool", Path(__file__).resolve().parents[1] / "pool" / "wb_pool.py")
wp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wp)


class ClassifyTests(unittest.TestCase):
    def test_codes_and_statuses(self):
        self.assertEqual(wp.classify(429, '{"code": 14018, "msg": "额度已用尽"}'), "quota")
        self.assertEqual(wp.classify(400, '{"code": 6004}'), "rate")
        self.assertEqual(wp.classify(429, "slow down"), "rate")
        self.assertEqual(wp.classify(400, '{"code":11128}'), "block")
        self.assertEqual(wp.classify(401, "<html>401 Authorization Required</html>"), "auth")
        self.assertEqual(wp.classify(502, "bad gateway"), "server")

    def test_request_errors_are_not_the_account(self):
        self.assertIsNone(wp.classify(400, '{"code": 11101, "msg": "Non-stream chat request is currently not supported"}'))
        self.assertIsNone(wp.classify(404, "no such model"))

    def test_assemble_stream_into_completion(self):
        lines = [
            'data: {"id":"c1","model":"hy4flash","choices":[{"delta":{"content":"Tree: "}}]}',
            'data: {"choices":[{"delta":{"reasoning_content":"look"}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a","function":{"name":"read_file","arguments":"{\\"p"}}]}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\": 1}"}}]}}]}',
            'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}',
            'data: {"choices":[],"usage":{"prompt_tokens":9,"credit":0.02}}',
            "data: [DONE]",
        ]
        r = wp.assemble(lines)
        msg = r["choices"][0]["message"]
        self.assertEqual(msg["content"], "Tree: ")
        self.assertEqual(msg["reasoning_content"], "look")
        self.assertEqual(msg["tool_calls"][0]["function"], {"name": "read_file", "arguments": '{"p": 1}'})
        self.assertEqual(r["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(r["usage"]["credit"], 0.02)
        self.assertEqual(r["model"], "hy4flash")

    def test_claims(self):
        self.assertEqual(wp.claims("x.eyJzdWIiOiJ1MSJ9.y"), {"sub": "u1"})
        self.assertEqual(wp.claims("garbage"), {})


class CatalogTests(unittest.TestCase):
    ITEMS = [
        {"userId": "other", "data": {"agents": [{"name": "cli", "models": ["glm-5.4"]}], "models": [{"id": "glm-5.4"}]}},
        {"userId": "u1", "data": {
            "agents": [{"name": "cli", "models": ["hy4flash", "deepseek-v4.1-flash"]}],
            "models": [
                {"id": "deepseek-v4.1-flash", "credits": "x0.11 credits", "supportsImages": True,
                 "reasoning": {"canDisableThinking": True, "supportedEfforts": ["low", "high", "max"]}},
                {"id": "hy4flash", "reasoning": {"supportedEfforts": ["high"]}},
                {"id": "kling-video-v3"},
                {"id": "glm-5.2", "reasoning": {"effort": "medium"}},
            ]}},
    ]

    def test_only_the_cli_agents_models_in_its_order(self):
        got = wp.parse_catalog(self.ITEMS, "u1")
        self.assertEqual([m["id"] for m in got], ["hy4flash", "deepseek-v4.1-flash"])
        ds = got[1]
        self.assertEqual(ds["efforts"], ["low", "high", "max"])
        self.assertTrue(ds["can_disable_thinking"])
        self.assertTrue(ds["supports_images"])
        self.assertEqual(ds["credits"], "x0.11 credits")

    def test_user_must_match(self):
        self.assertEqual([m["id"] for m in wp.parse_catalog(self.ITEMS, "other")], ["glm-5.4"])
        self.assertIsNone(wp.parse_catalog(self.ITEMS, "nobody"))
        self.assertIsNone(wp.parse_catalog({"productFeatures": {}}, "u1"))

    def test_single_effort_field(self):
        self.assertEqual(wp.model_entry({"id": "glm-5.2", "reasoning": {"effort": "medium"}})["efforts"], ["medium"])

    def test_catalog_lives_next_to_the_sign_in(self):
        a = {"auth_dir": "/h/acc-b/home/.local/share/CodeBuddyExtension/Data/Public/auth"}
        self.assertEqual(wp.catalog_glob(a).replace("\\", "/"), "/h/acc-b/home/.codebuddy/local_storage/*.info")
        self.assertEqual(wp.catalog_glob({"auth_dir": "x", "catalog": "/c/*.info"}), "/c/*.info")

    def test_catalog_for_reads_newest_file(self):
        d = Path(tempfile.mkdtemp())
        (d / "a.info").write_text(json.dumps(self.ITEMS), encoding="utf-8")
        got = wp.catalog_for({"auth_dir": "x", "catalog": str(d / "*.info")}, "u1")
        self.assertEqual(got[0]["id"], "hy4flash")


if __name__ == "__main__":
    unittest.main()
