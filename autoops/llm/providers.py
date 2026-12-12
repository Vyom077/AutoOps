"""Hosted LLM providers: ids, model presets, plain-language errors, and the adapter protocol.

AutoOps talks to three kinds of model servers, all through the same small interface:

* ``openai``    OpenAI itself, or any OpenAI-compatible server (Ollama, vLLM, LM Studio) via a
                base URL (the code lives in :mod:`autoops.llm.client`, next to the guard that
                redacts and accounts for every call)
* ``anthropic`` Claude, through the official ``anthropic`` SDK
                (:mod:`autoops.llm.anthropic_provider`)
* ``gemini``    Google Gemini, through the official ``google-genai`` SDK
                (:mod:`autoops.llm.gemini_provider`)

Each role (fast / reasoning / code) and the embeddings can use a different provider.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from autoops.egress import Destination

ProviderId = Literal["openai", "anthropic", "gemini"]
Role = Literal["fast", "reasoning", "code"]
PROVIDER_ORDER: tuple[ProviderId, ...] = ("openai", "anthropic", "gemini")
ROLES: tuple[Role, ...] = ("fast", "reasoning", "code")


@dataclass(frozen=True)
class ProviderInfo:
    id: ProviderId
    label: str
    host: str  # where requests go by default
    key_url: str  # where a user creates a key
    embeddings: bool  # the provider offers an embeddings API
    destination: Destination  # how its traffic is accounted on the Data & privacy page


PROVIDERS: dict[ProviderId, ProviderInfo] = {
    "openai": ProviderInfo(
        "openai", "OpenAI", "api.openai.com", "https://platform.openai.com/api-keys", True, "llm"
    ),
    "anthropic": ProviderInfo(
        "anthropic",
        "Anthropic (Claude)",
        "api.anthropic.com",
        "https://platform.claude.com/settings/keys",
        False,  # Anthropic has no embeddings API
        "anthropic",
    ),
    "gemini": ProviderInfo(
        "gemini",
        "Google Gemini",
        "generativelanguage.googleapis.com",
        "https://aistudio.google.com/apikey",
        True,
        "gemini",
    ),
}

# Default model per provider and role. Any model id the provider serves can be typed in;
# "Test connection" lists what the key can really use. Ids were taken from the providers'
# release notes (Gemini ids could not be confirmed on the official page from the build sandbox).
PRESETS: dict[ProviderId, dict[str, str | None]] = {
    "openai": {
        "fast": "gpt-6-luna",
        "reasoning": "gpt-6-luna",
        "code": "gpt-6-sol",
        "embed": "text-embedding-3-small",
    },
    "anthropic": {
        "fast": "claude-haiku-5-5",
        "reasoning": "claude-sonnet-5-5",
        "code": "claude-opus-5-5",
        "embed": None,
    },
    "gemini": {
        "fast": "gemini-3.5-flash-lite",
        "reasoning": "gemini-3.8-flash",
        "code": "gemini-3.1-pro-preview",
        "embed": "gemini-embedding-2",
    },
}
SUGGESTED_MODELS: dict[ProviderId, list[str]] = {
    "openai": ["gpt-6-sol", "gpt-6-luna"],
    "anthropic": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1"],
    "gemini": ["gemini-3.1-pro-preview", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
}
SUGGESTED_EMBED: dict[ProviderId, list[str]] = {
    "openai": ["text-embedding-3-small", "text-embedding-3-large"],
    "anthropic": [],
    "gemini": ["gemini-embedding-2", "gemini-embedding-001"],
}
ROLE_HELP: dict[str, str] = {
    "fast": "Short summaries and postmortem drafts. Cheap and quick is best.",
    "reasoning": "Root-cause analysis and choosing the fix. Use a strong thinking model.",
    "code": "Writes the code fix for a pull / merge request. Use your best coding model.",
}


@dataclass(frozen=True)
class Reply:
    """What an adapter returns: the parsed object, the model that answered, token usage."""

    parsed: BaseModel | None
    model: str
    tokens: int | None


class ProviderAdapter(Protocol):
    """A hosted provider. Text passed in is ALREADY redacted by the caller (autoops.llm.client);
    `sent` records the outbound bytes for the Data & privacy page."""

    provider: ProviderId

    async def structured(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: type[Any],
        temperature: float,
        sent: Callable[[int], None],
    ) -> Reply: ...

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...

    async def list_models(self) -> list[str]: ...

    async def ping(self, model: str, sent: Callable[[int], None]) -> None: ...


class ModelRefused(RuntimeError):
    """The provider's safety system declined the request (HTTP 200, stop_reason 'refusal')."""


# ---------------------------------------------------------------- plain-language errors

_KEYISH = re.compile(
    r"(sk-[A-Za-z0-9_\-*.]{4,}|AIza[0-9A-Za-z_\-]{10,}|Bearer\s+\S+|glpat-\S+|ghp_\S+|"
    r"github_pat_\S+)"
)


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value < 600:
            return value
    return None


def friendly_error(exc: BaseException, provider: ProviderId | None = None) -> str:
    """A provider error in words a user can act on: no key fragments, no walls of text."""
    name = exc.__class__.__name__
    label = PROVIDERS[provider].label if provider else "the provider"
    text = str(exc)
    status = _status_of(exc)
    # Gemini answers an invalid key with HTTP 400 / API_KEY_INVALID, not 401
    if "API_KEY_INVALID" in text or "API key not valid" in text:
        status = 401
    if isinstance(exc, ModelRefused):
        return f"the model declined this request (safety filter): {str(exc)[:160]}"
    key_where = "Settings → LLM"
    if status == 401 or name == "AuthenticationError":
        return (
            f"401: the {label} API key was rejected (wrong, revoked or from another account); "
            f"re-enter it in {key_where}"
            if provider
            else f"401: the API key was rejected (wrong, revoked or from another account); "
            f"re-enter it in {key_where}"
        )
    if status == 403 or name == "PermissionDeniedError":
        return (
            f"403: this {label} key may not use that model; check the model name and your plan"
            if provider
            else "403: this key may not use that model; check the model name and your plan"
        )
    if status == 404 or name == "NotFoundError":
        return (
            "404: the model or endpoint was not found; check the model name and the base URL "
            f"in {key_where}"
        )
    if status == 429 or name == "RateLimitError":
        return "429: rate limit or quota exceeded at the provider; wait or check your billing"
    if status in (500, 502, 503, 504, 529) or name in ("OverloadedError", "InternalServerError"):
        return f"{status or 'server'}: {label} is overloaded or having trouble; try again shortly"
    text = _KEYISH.sub("[key]", f"{name}: {text}")
    text = re.sub(r"\s+", " ", text)
    return text[:240] + ("…" if len(text) > 240 else "")


def label_model(provider: ProviderId, model: str) -> str:
    """How a model is shown in the incident timeline: OpenAI ids stay as they were; the other
    providers are prefixed so the timeline says which provider answered."""
    return model if provider == "openai" else f"{provider}/{model}"


# ---------------------------------------------------------------- routing (pure functions)
# They read a RuntimeSettings (duck-typed here to avoid an import cycle) and decide which
# provider and model answers each role; the LLM class, /settings and the readiness checklist
# all use the same answer.


def has_key(s: Any, provider: ProviderId) -> bool:
    return bool(getattr(s, f"{provider}_api_key", ""))


def _foreign(model: str, provider: ProviderId, table: dict[ProviderId, list[str]]) -> bool:
    """Is `model` a well-known id of ANOTHER provider (e.g. a gpt id on the Anthropic route)?"""
    return any(model in ids for p, ids in table.items() if p != provider)


def model_for_route(s: Any, role: Role, provider: ProviderId) -> str:
    """The model to use for `role` on `provider`: the configured one when the role is routed to
    this provider (and it is not another provider's id), otherwise the provider's preset."""
    configured = str(getattr(s, f"model_{role}", "") or "")
    if (
        getattr(s, f"provider_{role}", "openai") == provider
        and configured
        and not _foreign(configured, provider, SUGGESTED_MODELS)
    ):
        return configured
    return str(PRESETS[provider][role])


def routes(s: Any, role: Role) -> list[tuple[ProviderId, str]]:
    """Ordered (provider, model) candidates for a role. The role's own provider comes first when
    it has a key; then every other provider that has a key, with that provider's preset model.
    Empty = offline (rule-based)."""
    mode = s.resolved_llm_mode()
    if mode == "off":
        return []
    if mode == "local":  # one OpenAI-compatible server inside your network, never a hosted API
        return [("openai", str(getattr(s, f"model_{role}", "")))] if s.llm_base_url else []
    wanted: ProviderId = getattr(s, f"provider_{role}", "openai")
    order = [wanted] + [p for p in PROVIDER_ORDER if p != wanted]
    return [(p, model_for_route(s, role, p)) for p in order if has_key(s, p)]


def embed_target(s: Any) -> tuple[ProviderId | None, str, str]:
    """(provider, model, note) for embeddings; provider None = the local hashing embedder."""
    mode = s.resolved_llm_mode()
    model = str(getattr(s, "embed_model", "") or "")
    if mode == "off":
        return None, model, "Rule-based mode: postmortem search uses local hashing."
    if mode == "local":
        return "openai", model, "Your local server (falls back to local hashing)."
    wanted: ProviderId = getattr(s, "embed_provider", "openai")
    order = [wanted] + [p for p in PROVIDER_ORDER if p != wanted]
    for p in order:
        if not PROVIDERS[p].embeddings or not has_key(s, p):
            continue
        preset = str(PRESETS[p]["embed"])
        chosen = model if p == wanted and not _foreign(model, p, SUGGESTED_EMBED) else preset
        note = (
            ""
            if p == wanted
            else (
                f"{PROVIDERS[wanted].label} is not usable for embeddings here; using "
                f"{PROVIDERS[p].label} instead."
            )
        )
        return p, chosen, note
    why = (
        f"{PROVIDERS[wanted].label} has no embeddings API"
        if not PROVIDERS[wanted].embeddings
        else f"no {PROVIDERS[wanted].label} key"
    )
    return None, model, f"{why}: postmortem search uses local hashing (no data leaves)."
