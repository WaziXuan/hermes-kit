"""codebuddy_cli setting (hide the CLI provider) and the shared credits snapshot both providers report."""
import importlib.util
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Window:
    label: str
    used_percent: float
    scope: str = "account"


@dataclass(frozen=True)
class Snapshot:
    provider: str
    source: str
    fetched_at: object
    windows: tuple = ()
    title: str = ""
    details: tuple = ()
    unavailable_reason: str = ""


def fake_modules(settings, registered):
    agent = ModuleType("agent")
    acp = ModuleType("agent.acp_client")
    acp.ACPClient = object
    usage = ModuleType("agent.account_usage")
    usage.AccountUsageSnapshot, usage.AccountUsageWindow = Snapshot, Window
    agent.acp_client, agent.account_usage = acp, usage
    providers = ModuleType("providers")
    providers.register_provider = registered.append
    base = ModuleType("providers.base")
    base.ProviderProfile = SimpleNamespace
    cfg = ModuleType("hermes_cli.config")
    cfg.load_config_readonly = lambda: {"plugins": {"entries": {"hermes-kit": {"settings": settings}}}}
    hermes_cli = ModuleType("hermes_cli")
    hermes_cli.config = cfg
    return {"agent": agent, "agent.acp_client": acp, "agent.account_usage": usage, "providers": providers,
            "providers.base": base, "hermes_cli": hermes_cli, "hermes_cli.config": cfg}


def load(folder, settings):
    registered = []
    path = ROOT / "providers" / folder
    spec = importlib.util.spec_from_file_location(f"switch_{folder}", path / "__init__.py",
                                                  submodule_search_locations=[str(path)])
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {spec.name: mod, **fake_modules(settings, registered)}):
        spec.loader.exec_module(mod)
    return mod, registered


CREDITS = {"remain": 120.5, "total": 500, "packages": [
    {"name": "Trial", "left": 20.5, "size": 100, "expires": "2026-12-31"},
    {"name": "Used up", "left": 0, "size": 50, "expires": "2026-12-01"}]}


class CliSwitchTests(unittest.TestCase):
    def test_cli_provider_registered_by_default(self):
        _, registered = load("codebuddy", {})
        self.assertEqual([p.name for p in registered], ["codebuddy"])

    def test_cli_provider_hidden_when_off(self):
        _, registered = load("codebuddy", {"codebuddy_cli": False})
        self.assertEqual(registered, [])

    def test_workbuddy_still_registered(self):
        _, registered = load("workbuddy", {"codebuddy_cli": False})
        self.assertEqual([p.name for p in registered], ["workbuddy"])


class CreditsTests(unittest.TestCase):
    def snapshot(self, folder, settings=None, data=CREDITS):
        mod, registered = load(folder, settings or {})
        profile = registered[0] if registered else getattr(mod, f"{folder}_profile")
        with patch.dict(sys.modules, fake_modules(settings or {}, [])):
            # workbuddy finds the module itself (sibling folder); codebuddy's is the same file
            credits = mod._cb_credits() if folder == "workbuddy" else _load_credits()
            self.assertIsNotNone(credits)
            with patch.object(credits, "fetch", return_value=data):
                if folder == "workbuddy":
                    with patch.object(mod, "_cb_credits", return_value=credits):
                        return profile.fetch_account_usage()
                return credits.usage_snapshot(profile.name, True)

    def test_workbuddy_reports_credits_and_live_packages(self):
        snap = self.snapshot("workbuddy")
        self.assertEqual(snap.provider, "workbuddy")
        labels = [w.label for w in snap.windows]
        self.assertEqual(labels, ["Credits 120.50/500", "Trial 20.50/100 · until 2026-12-31"])
        self.assertEqual([w.scope for w in snap.windows], ["account", "model"])

    def test_credits_off(self):
        snap = self.snapshot("workbuddy", {"codebuddy_credits": False})
        self.assertIn("off", snap.unavailable_reason)
        self.assertEqual(snap.windows, ())

    def test_no_sign_in(self):
        snap = self.snapshot("workbuddy", data=None)
        self.assertIn("sign-in", snap.unavailable_reason)

    def test_codebuddy_snapshot_matches(self):
        snap = self.snapshot("codebuddy")
        self.assertEqual(snap.provider, "codebuddy")
        self.assertEqual(len(snap.windows), 2)


class PoolCreditsTests(unittest.TestCase):
    POOL = [{"name": "oof", "remain": 1500.0, "total": 3000.0, "packages": []},
            {"name": "cherrrish", "remain": 10.0, "total": 100.0, "packages": []},
            {"name": "broken", "error": "billing HTTP 403"}]

    def usage(self, accounts, settings=None):
        settings = {"workbuddy_pool_url": "http://pool:8795/v2", **(settings or {})}
        mod, registered = load("workbuddy", settings)
        profile = registered[0]
        with patch.dict(sys.modules, fake_modules(settings, [])):
            credits = mod._cb_credits()
            with patch.object(mod, "_cb_credits", return_value=credits),                     patch.object(mod, "_pool_credits", return_value=accounts) as asked,                     patch.object(credits, "fetch", side_effect=AssertionError("local sign-in must not be used")):
                snap = profile.fetch_account_usage(api_key="pool-key")
        return snap, asked

    def test_pool_accounts_become_rows(self):
        snap, asked = self.usage(self.POOL)
        self.assertEqual(asked.call_args.args, ("http://pool:8795/v2", "pool-key"))
        self.assertEqual([w.label for w in snap.windows], ["Credits 1510.00/3100", "oof 1500.00/3000", "cherrrish 10.00/100"])
        self.assertEqual([round(w.used_percent) for w in snap.windows], [51, 50, 90])
        self.assertEqual([w.scope for w in snap.windows], ["account", "model", "model"])
        self.assertIn("broken: billing HTTP 403", snap.details)

    def test_pool_unreachable(self):
        snap, _ = self.usage(None)
        self.assertEqual(snap.windows, ())
        self.assertIn("unreachable", snap.unavailable_reason)

    def test_no_pool_uses_local_sign_in(self):
        mod, registered = load("workbuddy", {})
        with patch.dict(sys.modules, fake_modules({}, [])):
            credits = mod._cb_credits()
            with patch.object(mod, "_cb_credits", return_value=credits),                     patch.object(mod, "_pool_credits", side_effect=AssertionError("no pool")),                     patch.object(credits, "fetch", return_value=CREDITS):
                snap = registered[0].fetch_account_usage()
        self.assertEqual(snap.windows[0].label, "Credits 120.50/500")


class ContextLengthTests(unittest.TestCase):
    def test_context_length_from_catalog(self):
        mod, registered = load("workbuddy", {})
        table = {"hy4flash": {"context_length": 960000}, "old": {"efforts": ["high"]}}
        with patch.object(mod.wb_util, "load_models", return_value=table):
            self.assertEqual(registered[0].get_model_context_length("hy4flash"), 960000)
            self.assertIsNone(registered[0].get_model_context_length("old"))
            self.assertIsNone(registered[0].get_model_context_length("missing"))


class RuntimeCopyTests(unittest.TestCase):
    def test_finds_credits_through_hermes_home_when_run_from_a_copy(self):
        import shutil
        import tempfile
        mod, _ = load("workbuddy", {})
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "runtime" / "workbuddy"
            copy.mkdir(parents=True)
            home = Path(tmp) / "home"
            kit = home / "plugins" / "hermes-kit" / "providers" / "codebuddy"
            kit.mkdir(parents=True)
            shutil.copy(ROOT / "providers" / "codebuddy" / "cb_credits.py", kit / "cb_credits.py")
            consts = ModuleType("hermes_constants")
            consts.get_hermes_home = lambda: home
            with patch.object(mod, "__file__", str(copy / "__init__.py")),                     patch.dict(sys.modules, {"hermes_constants": consts}):
                credits = mod._cb_credits()
            self.assertIsNotNone(credits)
            self.assertTrue(hasattr(credits, "usage_snapshot"))


def _load_credits():
    spec = importlib.util.spec_from_file_location("cb_credits_t", ROOT / "providers" / "codebuddy" / "cb_credits.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


if __name__ == "__main__":
    unittest.main()
