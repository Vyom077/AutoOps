"""Dashboard-editable runtime settings. Database overrides win over the environment.

Secrets (OpenAI, Anthropic and Gemini keys, Slack webhook, Git tokens) are write-only: they are
stored, used, and reported as ``*_set`` booleans, but never returned by the API.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from autoops.config import Mode, Settings
from autoops.db import Database, KeyValue
from autoops.llm import providers as prov
from autoops.security_config import SecuritySettings

KV_KEY = "settings"
LLMModeSetting = Literal["auto", "off", "openai", "local"]
LLMApi = Literal["responses", "chat"]
ProviderId = prov.ProviderId
RoleId = prov.Role


class RuntimeSettings(BaseModel):
    """Effective settings, including secrets. Internal only."""

    mode: Mode = Mode.APPROVAL
    auto_remediation_enabled: bool = True
    max_auto_actions_per_hour: int = Field(10, ge=0)
    verification_timeout_seconds: int = Field(90, ge=1)
    investigation_log_lines: int = Field(200, ge=1, le=5000)
    dedupe_window_minutes: int = Field(10, ge=0)
    openai_api_key: str = ""
    model_fast: str = "gpt-6-luna"
    model_reasoning: str = "gpt-6-luna"
    model_code: str = "gpt-6-sol"
    embed_model: str = "text-embedding-3-small"
    temperature: float = Field(0.2, ge=0, le=2)
    slack_webhook: str = ""
    slack_channel: str | None = None
    github_token: str = ""
    gitlab_token: str = ""
    # more hosted providers next to OpenAI; each role (and the embeddings) picks its own
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    anthropic_base_url: str | None = None  # e.g. a corporate gateway; empty = api.anthropic.com
    gemini_base_url: str | None = None
    provider_fast: ProviderId = "openai"
    provider_reasoning: ProviderId = "openai"
    provider_code: ProviderId = "openai"
    embed_provider: ProviderId = "openai"
    llm_mode: LLMModeSetting = "auto"
    llm_base_url: str | None = None
    llm_api: LLMApi | None = None  # None -> chat for `local`, responses otherwise
    llm_redact: bool = True

    @classmethod
    def from_env(cls, env: Settings) -> RuntimeSettings:
        sec = SecuritySettings()
        values: dict[str, Any] = {
            "llm_mode": sec.llm_mode,
            "llm_base_url": getattr(env, "openai_base_url", None) or None,
            "llm_api": sec.llm_api,
            "llm_redact": sec.redact,
        }
        values.update({name: getattr(env, name) for name in cls.model_fields if hasattr(env, name)})
        return cls.model_validate(values)

    @field_validator("llm_mode", mode="before")
    @classmethod
    def _mode_alias(cls, value: Any) -> Any:
        """`hosted` is the clearer name for what `openai` always meant: hosted providers."""
        return "openai" if isinstance(value, str) and value.strip().lower() == "hosted" else value

    @field_validator("llm_base_url", "anthropic_base_url", "gemini_base_url")
    @classmethod
    def _clean_url(cls, value: str | None) -> str | None:
        return (value or "").strip().rstrip("/") or None

    def resolved_llm_mode(self) -> Literal["off", "openai", "local"]:
        """`auto` means hosted ("openai") when ANY provider key is set, otherwise off. In
        mode `openai`, "openai" stands for all hosted providers (OpenAI, Anthropic, Gemini)."""
        if self.llm_mode == "auto":
            keyed = self.openai_api_key or self.anthropic_api_key or self.gemini_api_key
            return "openai" if keyed else "off"
        return self.llm_mode

    def resolved_llm_api(self) -> LLMApi:
        return self.llm_api or ("chat" if self.resolved_llm_mode() == "local" else "responses")


# ---- API shapes ----


KeySource = Literal["dashboard", "env", "none"]


class ProviderOut(BaseModel):
    id: ProviderId
    label: str
    host: str
    key_url: str
    embeddings: bool  # False: the provider has no embeddings API (Anthropic)
    api_key_set: bool
    api_key_source: KeySource
    base_url: str | None = None


class RoleOut(BaseModel):
    provider: ProviderId  # what is configured
    model: str
    help: str = ""
    effective_provider: ProviderId | None = None  # what really answers (None = rule-based)
    effective_model: str | None = None
    fallback: bool = False  # the configured provider has no key, so another one answers
    warning: str | None = None


class EmbedOut(BaseModel):
    provider: ProviderId
    model: str
    effective_provider: ProviderId | None = None  # None = local hashing, nothing leaves
    effective_model: str | None = None
    note: str = ""


class LLMSettingsOut(BaseModel):
    provider: Literal["openai"] = "openai"
    api_key_set: bool
    api_key_source: KeySource = "none"  # where the key in use comes from; a dashboard value wins
    model_fast: str
    model_reasoning: str
    model_code: str
    embed_model: str
    temperature: float
    mode: LLMModeSetting = "auto"
    base_url: str | None = None
    api: LLMApi = "responses"
    redact: bool = True
    providers: dict[str, ProviderOut] = Field(default_factory=dict)
    roles: dict[str, RoleOut] = Field(default_factory=dict)
    embed: EmbedOut | None = None


class IntegrationsOut(BaseModel):
    slack_webhook_set: bool
    slack_channel: str | None
    github_token_set: bool
    gitlab_token_set: bool = False
    github_token_source: KeySource = "none"
    gitlab_token_source: KeySource = "none"


class SettingsOut(BaseModel):
    mode: Mode
    auto_remediation_enabled: bool
    max_auto_actions_per_hour: int
    verification_timeout_seconds: int
    investigation_log_lines: int
    dedupe_window_minutes: int
    llm: LLMSettingsOut
    integrations: IntegrationsOut

    @classmethod
    def of(cls, s: RuntimeSettings, overridden: frozenset[str] = frozenset()) -> SettingsOut:
        def src(field: str) -> KeySource:
            if not getattr(s, field):
                return "none"
            return "dashboard" if field in overridden else "env"

        return cls(
            mode=s.mode,
            auto_remediation_enabled=s.auto_remediation_enabled,
            max_auto_actions_per_hour=s.max_auto_actions_per_hour,
            verification_timeout_seconds=s.verification_timeout_seconds,
            investigation_log_lines=s.investigation_log_lines,
            dedupe_window_minutes=s.dedupe_window_minutes,
            llm=LLMSettingsOut(
                api_key_set=bool(s.openai_api_key),
                api_key_source=src("openai_api_key"),
                model_fast=s.model_fast,
                model_reasoning=s.model_reasoning,
                model_code=s.model_code,
                embed_model=s.embed_model,
                temperature=s.temperature,
                mode=s.llm_mode,
                base_url=s.llm_base_url,
                api=s.resolved_llm_api(),
                redact=s.llm_redact,
                providers=_providers_out(s, src),
                roles=_roles_out(s),
                embed=_embed_out(s),
            ),
            integrations=IntegrationsOut(
                slack_webhook_set=bool(s.slack_webhook),
                slack_channel=s.slack_channel,
                github_token_set=bool(s.github_token),
                gitlab_token_set=bool(s.gitlab_token),
                github_token_source=src("github_token"),
                gitlab_token_source=src("gitlab_token"),
            ),
        )


def _providers_out(s: RuntimeSettings, src: Callable[[str], KeySource]) -> dict[str, ProviderOut]:
    base = {
        "openai": s.llm_base_url,
        "anthropic": s.anthropic_base_url,
        "gemini": s.gemini_base_url,
    }
    out: dict[str, ProviderOut] = {}
    for pid, info in prov.PROVIDERS.items():
        out[pid] = ProviderOut(
            id=pid,
            label=info.label,
            host=info.host,
            key_url=info.key_url,
            embeddings=info.embeddings,
            api_key_set=prov.has_key(s, pid),
            api_key_source=src(f"{pid}_api_key"),
            base_url=base[pid],
        )
    return out


def _roles_out(s: RuntimeSettings) -> dict[str, RoleOut]:
    out: dict[str, RoleOut] = {}
    for role in prov.ROLES:
        wanted: ProviderId = getattr(s, f"provider_{role}")
        chain = prov.routes(s, role)
        eff = chain[0] if chain else None
        fallback = bool(eff) and s.resolved_llm_mode() == "openai" and eff[0] != wanted
        warning = None
        if s.resolved_llm_mode() == "openai" and not prov.has_key(s, wanted):
            label = prov.PROVIDERS[wanted].label
            warning = f"No {label} key: " + (
                f"{prov.PROVIDERS[eff[0]].label} answers instead."
                if eff
                else "no provider has a key, so the rule-based path is used."
            )
        out[role] = RoleOut(
            provider=wanted,
            model=getattr(s, f"model_{role}"),
            help=prov.ROLE_HELP[role],
            effective_provider=eff[0] if eff else None,
            effective_model=eff[1] if eff else None,
            fallback=fallback,
            warning=warning,
        )
    return out


def _embed_out(s: RuntimeSettings) -> EmbedOut:
    eff, model, note = prov.embed_target(s)
    return EmbedOut(
        provider=s.embed_provider,
        model=s.embed_model,
        effective_provider=eff,
        effective_model=model if eff else None,
        note=note,
    )


class ProviderIn(BaseModel):
    api_key: str | None = None  # write-only; "" clears, omitted keeps
    base_url: str | None = None


class RoleIn(BaseModel):
    provider: ProviderId | None = None
    model: str | None = None


class LLMSettingsIn(BaseModel):
    provider: Literal["openai"] | None = None
    providers: dict[ProviderId, ProviderIn] | None = None
    roles: dict[RoleId, RoleIn] | None = None
    embed: RoleIn | None = None
    api_key: str | None = None
    model_fast: str | None = None
    model_reasoning: str | None = None
    model_code: str | None = None
    embed_model: str | None = None
    temperature: float | None = Field(None, ge=0, le=2)
    mode: LLMModeSetting | None = None
    base_url: str | None = None
    api: LLMApi | None = None
    redact: bool | None = None

    @field_validator("mode", mode="before")
    @classmethod
    def _mode_alias(cls, value: Any) -> Any:
        return "openai" if isinstance(value, str) and value.strip().lower() == "hosted" else value


class IntegrationsIn(BaseModel):
    slack_webhook: str | None = None
    slack_channel: str | None = None
    github_token: str | None = None
    gitlab_token: str | None = None


class SettingsIn(BaseModel):
    """PUT body. Every field is optional; omitted fields keep their value.

    Secrets: an empty string clears, omitted keeps. `*_set` fields are accepted and ignored so
    the dashboard can send back what it received.
    """

    mode: Mode | None = None
    auto_remediation_enabled: bool | None = None
    max_auto_actions_per_hour: int | None = Field(None, ge=0)
    verification_timeout_seconds: int | None = Field(None, ge=1)
    investigation_log_lines: int | None = Field(None, ge=1, le=5000)
    dedupe_window_minutes: int | None = Field(None, ge=0)
    llm: LLMSettingsIn | None = None
    integrations: IntegrationsIn | None = None

    @staticmethod
    def _flatten_providers(llm: dict[str, Any], out: dict[str, Any]) -> None:
        """`llm.providers`, `llm.roles` and `llm.embed` (the multi-provider shape) become flat
        settings fields. `llm.api_key` / `llm.base_url` keep meaning OpenAI."""
        providers = llm.pop("providers", None) or {}
        for pid, body in providers.items():
            if "api_key" in body and body["api_key"] is not None:
                out[f"{pid}_api_key"] = _clean_secret(body["api_key"])
            if "base_url" in body:
                url = (body["base_url"] or "").strip() or None
                out["llm_base_url" if pid == "openai" else f"{pid}_base_url"] = url
        roles = llm.pop("roles", None) or {}
        for role, body in roles.items():
            if body.get("provider"):
                out[f"provider_{role}"] = body["provider"]
                if not body.get("model"):  # a new provider without a model: its preset
                    out[f"model_{role}"] = prov.PRESETS[body["provider"]][role]
            if body.get("model"):
                out[f"model_{role}"] = body["model"].strip()
        embed = llm.pop("embed", None)
        if embed:
            if embed.get("provider"):
                out["embed_provider"] = embed["provider"]
                preset = prov.PRESETS[embed["provider"]]["embed"]
                if not embed.get("model") and preset:
                    out["embed_model"] = preset
            if embed.get("model"):
                out["embed_model"] = embed["model"].strip()

    def flatten(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        top = self.model_dump(exclude_unset=True, exclude={"llm", "integrations"})
        out.update({k: v for k, v in top.items() if v is not None})
        if self.llm is not None:
            llm = self.llm.model_dump(exclude_unset=True, exclude={"provider"})
            self._flatten_providers(llm, out)
            if "api_key" in llm:
                key = llm.pop("api_key")
                if key is not None:
                    out["openai_api_key"] = _clean_secret(key)
            if "base_url" in llm:  # explicit null / empty clears the override
                out["llm_base_url"] = (llm.pop("base_url") or "").strip() or None
            for field, target in (
                ("mode", "llm_mode"),
                ("api", "llm_api"),
                ("redact", "llm_redact"),
            ):
                if field in llm:
                    value = llm.pop(field)
                    if value is not None:
                        out[target] = value
            out.update({k: v for k, v in llm.items() if v is not None})
        if self.integrations is not None:
            integ = self.integrations.model_dump(exclude_unset=True)
            for key in ("slack_webhook", "github_token", "gitlab_token"):
                if key in integ and integ[key] is not None:
                    out[key] = _clean_secret(integ[key])
            if "slack_channel" in integ:
                out["slack_channel"] = integ["slack_channel"] or None
        return out


def _clean_secret(value: str) -> str:
    """A pasted key often carries a trailing newline or quotes: drop them, or the provider
    answers 401 for a key that looks right."""
    return value.strip().strip("\"'").strip()


class SettingsStore:
    def __init__(self, db: Database, env: Settings):
        self.db = db
        self.env = env
        self._current = RuntimeSettings.from_env(env)
        self.overridden: frozenset[str] = frozenset()  # fields set from the dashboard
        self._listeners: list[Callable[[RuntimeSettings, set[str]], Any]] = []

    @property
    def current(self) -> RuntimeSettings:
        return self._current

    def on_change(self, listener: Callable[[RuntimeSettings, set[str]], Any]) -> None:
        self._listeners.append(listener)

    async def load(self) -> RuntimeSettings:
        async with self.db.session() as session:
            row = await session.get(KeyValue, KV_KEY)
            overrides = dict(row.value or {}) if row else {}
        base = RuntimeSettings.from_env(self.env).model_dump()
        known = {k: v for k, v in overrides.items() if k in RuntimeSettings.model_fields}
        self._current = RuntimeSettings.model_validate({**base, **known})
        self.overridden = frozenset(k for k, v in known.items() if v not in ("", None))
        return self._current

    async def update(self, patch: SettingsIn) -> tuple[RuntimeSettings, set[str]]:
        changes = patch.flatten()
        if (
            self._current.llm_api is None
            and changes.get("llm_api") == self._current.resolved_llm_api()
        ):
            # the dashboard echoes the resolved default back; do not pin it (local -> chat)
            changes.pop("llm_api")
        merged = RuntimeSettings.model_validate({**self._current.model_dump(), **changes})
        changed = {k for k in changes if getattr(self._current, k) != getattr(merged, k)}
        async with self.db.session() as session:
            row = await session.get(KeyValue, KV_KEY)
            overrides = dict(row.value or {}) if row else {}
            overrides.update(merged.model_dump(mode="json", include=set(changes)))
            if row is None:
                session.add(KeyValue(key=KV_KEY, value=overrides))
            else:
                row.value = overrides
            await session.commit()
        self._current = merged
        fields = RuntimeSettings.model_fields
        self.overridden = frozenset(
            k for k, v in overrides.items() if k in fields and v not in ("", None)
        )
        for listener in self._listeners:
            result = listener(merged, changed)
            if hasattr(result, "__await__"):
                await result
        return merged, changed
