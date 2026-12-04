"""Tests for providers/workbuddy/wb_util.py (no Hermes needed)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("wb_util", ROOT / "providers" / "workbuddy" / "wb_util.py")
wb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wb)


class ClassifyTests(unittest.TestCase):
    def test_quota_code_is_billing_even_inside_429(self):
        body = {"code": 14018, "msg": "额度已用尽"}
        self.assertEqual(wb.classify(429, body), {"reason": "billing"})

    def test_quota_text_without_code(self):
        self.assertEqual(wb.classify(400, "您的额度已经用尽，请购买加量包"), {"reason": "billing"})

    def test_rate_limit_code_without_429(self):
        self.assertEqual(wb.classify(400, '{"code": 6004, "msg": "x"}'), {"reason": "rate_limit"})

    def test_plain_429_left_to_hermes(self):
        self.assertIsNone(wb.classify(429, "Too Many Requests"))

    def test_channel_block(self):
        body = '{"code":11128,"msg":"Illegal API invocation from an unapproved channel"}'
        self.assertEqual(wb.classify(400, body), {"reason": "upstream_blocked"})

    def test_unrelated_error(self):
        self.assertIsNone(wb.classify(500, '{"code": 500, "msg": "internal"}'))


class GuardTests(unittest.TestCase):
    def test_developer_folded_into_first_system(self):
        msgs = [{"role": "user", "content": "hi"}, {"role": "system", "content": "S"},
                {"role": "developer", "content": "D"}]
        out = wb.guard_messages(msgs)
        self.assertEqual(out[0], {"role": "system", "content": "S\n\nD"})
        self.assertEqual([m["role"] for m in out], ["system", "user"])

    def test_developer_only_becomes_system(self):
        out = wb.guard_messages([{"role": "developer", "content": "D"}, {"role": "user", "content": "hi"}])
        self.assertEqual(out[0], {"role": "system", "content": "D"})

    def test_list_content_keeps_parts(self):
        msgs = [{"role": "system", "content": [{"type": "text", "text": "S", "cache_control": {"type": "x"}}]},
                {"role": "developer", "content": "D"}, {"role": "user", "content": "hi"}]
        out = wb.guard_messages(msgs)
        self.assertEqual(out[0]["content"][0]["cache_control"], {"type": "x"})
        self.assertEqual(out[0]["content"][-1], {"type": "text", "text": "D"})

    def test_already_fine_is_unchanged(self):
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "hi"}]
        self.assertEqual(wb.guard_messages(msgs), msgs)

    def test_no_system_left_alone(self):
        msgs = [{"role": "user", "content": "hi"}]
        self.assertEqual(wb.guard_messages(msgs), msgs)


class EffortTests(unittest.TestCase):
    def test_clamped_to_model_levels(self):
        self.assertEqual(wb.effort_for({"effort": "xhigh"}, ["low", "high", "max"]), "high")
        self.assertEqual(wb.effort_for({"effort": "max"}, ["low", "high", "max"]), "max")
        self.assertEqual(wb.effort_for({"enabled": True, "effort": "low"}, ["high"]), "low")  # never raised

    def test_disabled_reasoning_is_none(self):
        self.assertEqual(wb.effort_for({"enabled": False}, ["low", "high"]), "none")

    def test_unknown_model_passes_request(self):
        self.assertEqual(wb.effort_for({"effort": "medium"}, None), "medium")

    def test_default_when_unset(self):
        self.assertEqual(wb.effort_for(None, ["low", "high", "max"]), wb.DEFAULT_EFFORT)


class HeaderTests(unittest.TestCase):
    @staticmethod
    def jwt(claims):
        import base64
        enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
        return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"

    def test_sign_in_token_names_its_account(self):
        self.assertEqual(wb.account_headers(self.jwt({"sub": "u-1", "exp": 1})),
                         {"X-User-Id": "u-1", "X-Product": "personal"})

    def test_api_key_is_saas(self):
        self.assertEqual(wb.account_headers("ck_abc.def"), {"X-Product": "SaaS"})

    def test_garbage_gets_nothing(self):
        self.assertEqual(wb.account_headers("not-a-token"), {})
        self.assertEqual(wb.account_headers("eyJ.@@@.x"), {})


class AssembleTests(unittest.TestCase):
    def test_text_reasoning_and_split_tool_call(self):
        from types import SimpleNamespace as NS

        def chunk(delta=None, finish=None, usage=None):
            return NS(id="c1", model="deepseek-v4.1-flash", usage=usage,
                      choices=[NS(delta=delta, finish_reason=finish)] if delta or finish else [])
        fn = lambda name, args: NS(name=name, arguments=args)  # noqa: E731
        chunks = [
            chunk(NS(content=None, reasoning_content="think", tool_calls=None)),
            chunk(NS(content="Reading.", reasoning_content=None, tool_calls=None)),
            chunk(NS(content=None, tool_calls=[NS(index=0, id="call_a", function=fn("read_file", '{"pa'))])),
            chunk(NS(content=None, tool_calls=[NS(index=0, id=None, function=fn(None, 'th": "x"}'))])),
            chunk(None, finish="tool_calls"),
            chunk(usage=NS(total_tokens=42)),
        ]
        r = wb.assemble(chunks)
        msg = r.choices[0].message
        self.assertEqual(msg.content, "Reading.")
        self.assertEqual(msg.reasoning_content, "think")
        self.assertEqual([(t.id, t.function.name, t.function.arguments) for t in msg.tool_calls],
                         [("call_a", "read_file", '{"path": "x"}')])
        self.assertEqual(r.choices[0].finish_reason, "tool_calls")
        self.assertEqual(r.usage.total_tokens, 42)

    def test_empty_stream(self):
        r = wb.assemble([])
        self.assertIsNone(r.choices[0].message.content)
        self.assertEqual(r.choices[0].finish_reason, "stop")


class ModelsTests(unittest.TestCase):
    def test_reads_codebuddy_cache(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            p.write_text(json.dumps({"glm-5.4": {"efforts": ["low", "high"]}}), encoding="utf-8")
            self.assertEqual(list(wb.load_models(p)), ["glm-5.4"])
            self.assertEqual(wb.load_models(Path(d) / "missing.json"), {})


class CatalogTableTests(unittest.TestCase):
    def test_pool_catalog_becomes_table(self):
        payload = {"object": "list", "data": [
            {"id": "hy4flash", "name": "Hy4 flash", "efforts": ["high"], "can_disable_thinking": False,
             "supports_images": True, "credits": "x0.03 credits"},
            {"id": "plain", "object": "model"}]}
        table = wb.catalog_table(payload)
        self.assertEqual(list(table), ["hy4flash"])
        self.assertEqual(table["hy4flash"]["efforts"], ["high"])
        self.assertIsNone(table["hy4flash"]["context_length"])
        table = wb.catalog_table({"data": [{"id": "hy4flash", "efforts": ["high"], "context_length": 960000}]})
        self.assertEqual(table["hy4flash"]["context_length"], 960000)
        self.assertEqual(wb.catalog_table({"data": [{"id": "x", "object": "model"}]}), {})

    def test_save_then_load_prefers_own_cache(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "workbuddy-models.json"
            self.assertTrue(wb.save_models({"glm-5.4": {"efforts": ["low"]}}, p))
            self.assertEqual(wb.load_models(p)["glm-5.4"]["efforts"], ["low"])
            self.assertFalse(wb.save_models({}, p))
            self.assertFalse(wb.models_stale(path=p))
            self.assertTrue(wb.models_stale(path=Path(d) / "missing.json"))


if __name__ == "__main__":
    unittest.main()


class RatesPluginTests(unittest.TestCase):
    TABLE = {"deepseek-v4.1-flash": {"credits": "x0.11 credits"}, "hy4flash-free": {"credits": "x0.00 credits"},
             "kimi-k3-1": {"credits": "x1.62 credits"}, "odd": {"credits": None}}

    def test_badges(self):
        self.assertEqual(wb.rates_table(self.TABLE),
                         {"deepseek-v4.1-flash": "×0.11", "hy4flash-free": "×0", "kimi-k3-1": "×1.62"})

    def test_written_only_where_desktop_keeps_plugins_and_only_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertFalse(wb.write_rates_plugin(self.TABLE, home=home))  # no desktop-plugins dir
            (home / "desktop-plugins").mkdir()
            self.assertTrue(wb.write_rates_plugin(self.TABLE, home=home))
            js = (home / "desktop-plugins" / "codebuddy-rates" / "plugin.js").read_text(encoding="utf-8")
            self.assertIn('"deepseek-v4.1-flash": "×0.11"', js)
            self.assertNotIn("/*__RATES__*/", js)
            self.assertIn("modelMenu.row", js)
            self.assertFalse(wb.write_rates_plugin(self.TABLE, home=home))  # unchanged
