from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from autoops import __version__
from autoops.api.deps import get_services
from autoops.services import Services

router = APIRouter(tags=["meta"])

NOT_CONFIGURED = "not configured"


class HealthOut(BaseModel):
    status: str
    version: str
    docker: bool
    llm: str
    qdrant: bool  # the embedded Qdrant counts: it is configured by default
    prometheus: bool | Literal["not configured"]
    lite: bool  # embedded storage: SQLite database + embedded Qdrant
    llm_mode: Literal["off", "openai", "local"]
    llm_providers: list[str] = []  # providers answering at least one role: openai/anthropic/gemini
    pr_watch_interval_seconds: float = 0  # how often open fix PRs are checked for a merge
    git_webhook_enabled: bool = False  # POST /webhooks/git is on (instant merge detection)


async def _check(coro: Any, timeout: float = 3.0) -> bool:
    try:
        return bool(await asyncio.wait_for(coro, timeout))
    except Exception:  # noqa: BLE001
        return False


async def _false() -> bool:
    return False


@router.get("/health", response_model=HealthOut)
async def health(services: Services = Depends(get_services)) -> HealthOut:
    docker, qdrant, prometheus = await asyncio.gather(
        _check(services.docker.ping() if services.docker else _false()),
        _check(services.knowledge.qdrant_ok()),
        _check(services.prometheus.ready() if services.prometheus else _false()),
    )
    resolver = getattr(services.settings, "resolved_llm_mode", None)
    llm_mode = resolver() if callable(resolver) else services.llm.provider.replace("offline", "off")
    return HealthOut(
        status="ok",
        version=__version__,
        docker=docker,
        llm=services.llm.provider,
        qdrant=qdrant,
        prometheus=prometheus if services.prometheus is not None else NOT_CONFIGURED,
        lite=services.env.lite,
        llm_mode=llm_mode,
        llm_providers=services.llm.providers_in_use,
        pr_watch_interval_seconds=services.env.pr_watch_interval_seconds,
        git_webhook_enabled=bool(services.env.git_webhook_secret.strip()),
    )
