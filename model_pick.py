"""Turn the model a user names for a subagent ("deepseek", "GLM 5.4", "claude opus", "codebuddy:kimi")
into a (provider, model) pair. Pure functions, no Hermes imports (delegation_backend.py feeds the catalog).
"""
from __future__ import annotations

from typing import Iterable, Mapping, Sequence

# name the user says -> "provider:model"; plugin setting delegation.backends.pick-model.aliases adds/overrides
DEFAULT_ALIASES = {
    "deepseek": "codebuddy:deepseek-v4.1-flash",
    "gemini": "antigravity-oauth:gemini-4-hydrogen",
    "hydrogen": "antigravity-oauth:gemini-4-hydrogen",
    "antigravity": "antigravity-oauth:gemini-4-hydrogen",
    "hunyuan": "codebuddy:hy4std",
    "混元": "codebuddy:hy4std",
    "智谱": "codebuddy:glm-5.4",
}
# plans the user already pays for come first when a name matches on several providers
DEFAULT_PREFER = ("workbuddy", "codebuddy", "antigravity-oauth", "anthropic")
# the same plan reached two ways: an alias naming the second goes to the first when it holds the model
# (workbuddy = HTTP with native tool calls and an account pool; codebuddy = the CLI over ACP)
SAME_PLAN = {"codebuddy": ("workbuddy",)}
PROVIDER_ALIASES = {"wb": "workbuddy", "cbc": "codebuddy", "agy": "antigravity-oauth", "antigravity": "antigravity-oauth",
                    "claude": "anthropic"}


class NoSuchModel(LookupError):
    pass


def norm(text: str) -> str:
    """"DeepSeek V4.1 Flash" == "deepseek-v4.1-flash"; keeps CJK letters."""
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def _order(catalog: Sequence[tuple[str, Sequence[str]]], prefer: Iterable[str]):
    prefer = [p for p in prefer]
    rank = {p: i for i, p in enumerate(prefer)}
    return sorted(catalog, key=lambda e: rank.get(e[0], len(rank)))  # stable: others keep catalog order


def _provider_for(hint: str, slugs: Sequence[str]) -> str | None:
    h = norm(hint)
    if not h:
        return None
    for alias, slug in PROVIDER_ALIASES.items():
        if h == norm(alias) and slug in slugs:
            return slug
    exact = [s for s in slugs if norm(s) == h]
    if exact:
        return exact[0]
    starts = [s for s in slugs if norm(s).startswith(h)]
    return starts[0] if len(starts) == 1 else None


def _match(q: str, models: Sequence[str]) -> str | None:
    """Best model id in one provider's list for query q (already normalised)."""
    if not q:
        return None
    keyed = [(m, norm(m)) for m in models]
    for test in (lambda k: k == q, lambda k: k.startswith(q), lambda k: q in k):
        hits = [m for m, k in keyed if test(k)]
        if hits:
            return hits[0]
    # vendor-prefixed ids ("anthropic/claude-opus-5.5"): match on the part after the slash
    tail = [(m, norm(m.rsplit("/", 1)[-1])) for m in models if "/" in m]
    for test in (lambda k: k == q, lambda k: k.startswith(q)):
        hits = [m for m, k in tail if test(k)]
        if hits:
            return hits[0]
    return None


def _same_plan(prov: str, model: str, catalog, prefer) -> str:
    """``prov``, or a provider for the same plan that ranks first in ``prefer`` and offers ``model``."""
    listed = dict(catalog)
    rank = {p: i for i, p in enumerate(prefer)}
    for alt in SAME_PLAN.get(prov, ()):
        if alt in listed and rank.get(alt, 99) < rank.get(prov, 99) and (not listed[alt] or model in listed[alt]):
            return alt
    return prov


def menu(catalog: Sequence[tuple[str, Sequence[str]]], prefer: Iterable[str] = DEFAULT_PREFER, per: int = 8) -> str:
    return "; ".join(f"{slug}: {', '.join(list(models)[:per])}" for slug, models in _order(catalog, prefer) if models)


def resolve(name: str, catalog: Sequence[tuple[str, Sequence[str]]], *,
            aliases: Mapping[str, str] | None = None, prefer: Iterable[str] = DEFAULT_PREFER) -> tuple[str, str]:
    """(provider, model) for the name the user gave. ``catalog`` = [(provider slug, [model ids]), ...] of the
    providers Hermes holds credentials for. Raises NoSuchModel with the choices when nothing fits."""
    raw = str(name or "").strip()
    if not raw:
        raise NoSuchModel("empty model name")
    slugs = [s for s, _ in catalog]
    table = {norm(k): v for k, v in {**DEFAULT_ALIASES, **dict(aliases or {})}.items() if isinstance(v, str)}

    target = table.get(norm(raw))
    if target and ":" in target:
        prov, model = (t.strip() for t in target.split(":", 1))
        return _same_plan(prov, model, catalog, prefer), model

    ordered = _order(catalog, prefer)
    # the whole string may be an exact id, slashes included ("anthropic/claude-opus-5.5" on nous)
    for slug, models in ordered:
        hit = next((m for m in models if norm(m) == norm(raw)), None)
        if hit:
            return slug, hit

    # "provider:model", "provider/model", "model@provider", "model on provider"
    for sep, prov_first in ((":", True), ("/", True), ("@", False), (" on ", False), (" via ", False)):
        if sep in raw.lower():
            idx = raw.lower().index(sep)
            a, b = raw[:idx], raw[idx + len(sep):]
            hint, rest = (a, b) if prov_first else (b, a)
            slug = _provider_for(hint, slugs)
            if slug:
                models = dict(catalog).get(slug) or []
                rest_target = table.get(norm(rest))
                if rest_target and rest_target.split(":", 1)[0] == slug:
                    return slug, rest_target.split(":", 1)[1]
                hit = _match(norm(rest), models)
                if hit:
                    return slug, hit
                if not models:  # provider without a listable catalog: trust the id as given
                    return slug, rest.strip()
                raise NoSuchModel(f"{slug} has no model like '{rest.strip()}'. It offers: {', '.join(models[:15])}")

    q = norm(raw)
    for slug, models in ordered:
        hit = _match(q, models)
        if hit:
            return slug, hit
    raise NoSuchModel(f"No configured provider offers a model like '{raw}'. Choices: {menu(catalog, prefer)}")
