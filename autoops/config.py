"""Process configuration from the environment (``AUTOOPS_*``) and ``.env``.

Values marked *runtime* can be overridden from the dashboard; overrides are stored in the
database (see :mod:`autoops.settings_store`) and win over the environment.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Mode(StrEnum):
    APPROVAL = "approval"
    AUTONOMOUS = "autonomous"
    OBSERVE = "observe"  # investigate and propose only: nothing is ever executed


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="AUTOOPS_", extra="ignore")

    # --- infrastructure ---
    # Lite mode (the default): SQLite + embedded Qdrant under `data_dir`, no Prometheus.
    data_dir: Path = Path("data")
    database_url: str = ""  # empty -> sqlite+aiosqlite:///{data_dir}/autoops.db
    projects_dir: Path = Path("projects")
    knowledge_dir: Path = Path("knowledge/postmortems")
    chaos_dir: Path = Path("chaos/scenarios")
    qdrant_url: str = ""  # empty -> embedded Qdrant (local mode) at {data_dir}/qdrant
    qdrant_collection: str = "postmortems"
    prometheus_url: str = ""  # empty -> metrics are skipped cleanly
    docker_enabled: bool = True
    cors_origins: str = "http://localhost:3000"
    dashboard_url: str = "http://localhost:8000"
    github_api_url: str = "https://api.github.com"
    gitlab_api_url: str = ""  # empty -> https://<host of the repository URL>/api/v4

    # --- background tasks ---
    docker_events_enabled: bool = True
    service_monitor_interval_seconds: float = 15.0  # 0 disables `service.health` events
    sse_ping_seconds: float = 15.0
    pr_watch_interval_seconds: float = 20.0  # polls open fix PRs for a merge; 0 disables
    git_webhook_secret: str = ""  # enables POST /webhooks/git (instant merge detection)
    verification_poll_seconds: float = 5.0
    verification_settle_seconds: float = 3.0

    # --- built-in detectors (no metrics needed) ---
    log_watch_enabled: bool = True
    log_watch_interval_seconds: float = 15.0
    log_error_burst_threshold: int = 15  # error lines per container within the window
    log_error_burst_window_seconds: float = 60.0
    health_probe_enabled: bool = True
    health_probe_interval_seconds: float = 15.0
    health_probe_failures: int = 3  # consecutive failures before HealthProbeFailing
    health_probe_timeout_seconds: float = 3.0

    # --- docker networks ---
    auto_join_networks: bool = True  # AutoOps connects itself to the networks of enabled projects
    self_container: str = ""  # AutoOps's own container id/name; empty -> $HOSTNAME

    # --- runtime (dashboard-editable) ---
    mode: Mode = Mode.APPROVAL
    auto_remediation_enabled: bool = True
    max_auto_actions_per_hour: int = 10
    verification_timeout_seconds: int = 90
    investigation_log_lines: int = 200
    dedupe_window_minutes: int = 10

    # LLM (OpenAI). Model IDs are configurable so they can be swapped without code changes.
    openai_api_key: str = ""
    openai_base_url: str | None = None
    # more hosted providers; roles and embeddings can each use any of them (docs/LLM_PROVIDERS.md)
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    anthropic_base_url: str | None = None
    gemini_base_url: str | None = None
    provider_fast: Literal["openai", "anthropic", "gemini"] = "openai"
    provider_reasoning: Literal["openai", "anthropic", "gemini"] = "openai"
    provider_code: Literal["openai", "anthropic", "gemini"] = "openai"
    embed_provider: Literal["openai", "anthropic", "gemini"] = "openai"
    model_fast: str = "gpt-6-luna"
    model_reasoning: str = "gpt-6-luna"
    model_code: str = "gpt-6-sol"
    embed_model: str = "text-embedding-3-small"
    temperature: float = 0.2
    llm_timeout_seconds: float = 60.0

    # --- diagnosis agent ---
    agent_max_tool_calls: int = 6  # extra evidence lookups per investigation
    eval_threshold: float = 0.7  # deterministic score below this escalates to a human
    eval_judge: bool = False  # also grade with an LLM judge, in the background

    # --- tracing (Langfuse). off | cloud | local; needs both keys ---
    tracing: Literal["off", "cloud", "local"] = "off"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""  # empty -> the default for `tracing`

    # integrations
    slack_webhook: str = ""
    slack_channel: str | None = None
    github_token: str = ""
    gitlab_token: str = ""

    @field_validator(
        "openai_api_key",
        "anthropic_api_key",
        "gemini_api_key",
        "github_token",
        "gitlab_token",
        "slack_webhook",
        mode="after",
    )
    @classmethod
    def _ignore_placeholder(cls, value: str) -> str:
        """`cp .env.example .env` must not turn a placeholder into a 'configured' secret."""
        v = value.strip()
        placeholders = (
            "sk-...",
            "sk-your-key-here",
            "sk-ant-...",
            "AIza...",
            "ghp_...",
            "glpat-...",
            "https://hooks.slack.com/services/...",
        )
        return "" if v in placeholders else v

    @model_validator(mode="after")
    def _default_database(self) -> Self:
        if not self.database_url.strip():
            self.database_url = f"sqlite+aiosqlite:///{(self.data_dir / 'autoops.db').resolve()}"
        return self

    @property
    def tracing_host(self) -> str:
        default = (
            "http://localhost:3100" if self.tracing == "local" else "https://cloud.langfuse.com"
        )
        return self.langfuse_host.strip().rstrip("/") or default

    @property
    def tracing_enabled(self) -> bool:
        keys = self.langfuse_public_key.strip() and self.langfuse_secret_key.strip()
        return self.tracing != "off" and bool(keys)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def embedded_qdrant(self) -> bool:
        return not self.qdrant_url.strip()

    @property
    def lite(self) -> bool:
        """Embedded storage: SQLite database and embedded Qdrant."""
        return self.is_sqlite and self.embedded_qdrant

    @property
    def qdrant_path(self) -> Path:
        return self.data_dir / "qdrant"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
