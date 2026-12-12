"""Response models for the v2 operations endpoints: network join and readiness."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

CheckStatus = Literal["ok", "warn", "fail", "skipped"]
CheckId = Literal[
    "containers_found",
    "docker_logs",
    "network_reachable",
    "health_urls",
    "metrics",
    "log_watch",
    "repository",
    "source_mapping",
    "policy",
    "llm",
]
CheckAction = Literal["join_network", "open_settings", "open_project"]


class NetworkEntry(BaseModel):
    name: str
    joined: bool
    containers: list[str] = Field(default_factory=list)


class NetworkInfo(BaseModel):
    self_container: str | None
    networks: list[NetworkEntry]


class ReadinessCheck(BaseModel):
    id: CheckId
    title: str
    status: CheckStatus
    detail: str
    fix: str | None = None
    action: CheckAction | None = None


class Readiness(BaseModel):
    project: str
    ready: bool  # no check failed
    passed: int  # ok + skipped
    total: int
    checks: list[ReadinessCheck]
