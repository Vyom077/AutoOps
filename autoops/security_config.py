"""Security / data-egress configuration (``AUTOOPS_*``), kept apart from :mod:`autoops.config`.

Variable names and defaults follow ``docs/DESIGN_V2.md``. ``DATA_DIR`` is read from the same
environment variable as the core settings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class SecuritySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="AUTOOPS_", extra="ignore")

    data_dir: Path = Path("./data")

    # --- auth ---
    auth_enabled: bool = True
    admin_password: str = ""  # generated on first start when empty
    secret_key: str = ""  # generated on first start when empty
    session_hours: float = 12.0
    api_token: str = ""  # optional static bearer token for scripts / CI
    webhook_token: str = ""  # when set, /webhooks/* require it

    # --- LLM / egress (initial values; the dashboard overrides them in the database) ---
    llm_mode: Literal["auto", "off", "openai", "local"] = "auto"
    llm_api: Literal["responses", "chat"] | None = None  # default: chat for local, else responses
    redact: bool = True
    redact_ips: bool = False
