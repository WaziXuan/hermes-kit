"""Delegation backend ``pick-model``: lets each ``delegate_task`` task name the model its subagent runs on.

Hermes' own default backend gives every subagent one model (``delegation.model``, else the parent's). This
one adds two optional per-task parameters, ``subagent_model`` and ``subagent_effort``: when the user names
a model ("let a DeepSeek subagent check these files"), the parent fills it in and the child runs on that
provider + model (model_pick.py matches the name against the providers Hermes holds credentials for).
Without them a task routes exactly like the default backend. Selected by ``delegation.backend: pick-model``
(bootstrap.ps1); hermes-kit setting ``subagent_models`` off = no parameters, default routing.
"""
from __future__ import annotations

import logging
from typing import Any, Mapping

from . import model_pick

logger = logging.getLogger(__name__)

NAME = "pick-model"
EFFORTS = ("low", "medium", "high", "xhigh", "max")

PARAMETERS = {
    "subagent_model": {
        "type": "string",
        "description": (
            "Model this subagent runs on, only when the user named one for the delegated work "
            "(e.g. 'deepseek', 'glm-5.4', 'kimi', 'minimax', 'hunyuan', 'gemini', 'claude opus', "
            "'codebuddy:glm-5.3'). Pass the user's name as said; it is matched against the configured "
            "providers. Omit to use the default subagent model."),
    },
    "subagent_effort": {
        "type": "string",
        "enum": list(EFFORTS),
        "description": "Reasoning effort for this subagent, only when the user asked for one. Omit otherwise.",
    },
}

GUIDANCE = ("When the user asks for a specific model for delegated work (\"use DeepSeek for this\", "
            "\"派个 GLM 子代理\"), set that task's subagent_model to the name they used; never pick one yourself.")


def catalog() -> list[tuple[str, list[str]]]:
    """[(provider slug, [model ids])] for every provider Hermes holds credentials for (no network)."""
    from hermes_cli.model_switch_providers import list_authenticated_providers

    try:
        from providers import get_provider_profile
    except Exception:  # pragma: no cover
        get_provider_profile = None
    out = []
    for entry in list_authenticated_providers(non_blocking_catalogs=True, probe_custom_providers=False):
        slug = str(entry.get("slug") or "").strip()
        if not slug:
            continue
        models = [str(m) for m in entry.get("models") or [] if m]
        if not models and get_provider_profile:
            profile = get_provider_profile(slug)
            models = [str(m) for m in getattr(profile, "fallback_models", ()) or () if m]
        out.append((slug, models))
    return out


def route(task: Mapping[str, Any], config: Mapping[str, Any], settings: Mapping[str, Any], *,
          load_catalog=catalog) -> dict[str, Any]:
    """The route for one task. Raises model_pick.NoSuchModel when the named model is not available."""
    base = {k: v for k, v in config.items() if k != "service_tier"}  # = default backend
    name = str(task.get("subagent_model") or "").strip()
    effort = str(task.get("subagent_effort") or "").strip().lower()
    if not name:
        if effort:
            base["reasoning_effort"] = effort
        return base
    aliases = settings.get("aliases") if isinstance(settings.get("aliases"), Mapping) else None
    prefer = settings.get("prefer") if isinstance(settings.get("prefer"), list) else model_pick.DEFAULT_PREFER
    provider, model = model_pick.resolve(name, load_catalog(), aliases=aliases, prefer=prefer)
    out = {k: v for k, v in base.items() if k in ("request_overrides",)}
    out.update(provider=provider, model=model, label=f"{model} @ {provider}")
    if effort:
        out["reasoning_effort"] = effort
    elif base.get("reasoning_effort"):
        out["reasoning_effort"] = base["reasoning_effort"]
    if isinstance(settings.get("fallback_providers"), list):
        out["fallback_providers"] = settings["fallback_providers"]
    return out


def make_provider(enabled):
    """The DelegationProvider subclass instance (imports Hermes; only called from register())."""
    from agent.delegation_provider import DelegationProvider, DelegationRouteError

    class PickModelDelegation(DelegationProvider):
        @property
        def name(self) -> str:
            return NAME

        @property
        def display_name(self) -> str:
            return "Pick model per subagent (hermes-kit)"

        @property
        def summary(self) -> str:
            return "Each subagent may run on a model the user names (DeepSeek, GLM, Gemini, Claude ...)."

        def task_parameters(self, config):
            return dict(PARAMETERS) if enabled() else {}

        def description(self, config):
            return GUIDANCE if enabled() else ""

        def route_task(self, task, config):
            try:
                return route(task, config, self.settings(config))
            except model_pick.NoSuchModel as exc:
                raise DelegationRouteError(f"{exc}. Ask the user which model they meant, or omit subagent_model.")

    return PickModelDelegation()
