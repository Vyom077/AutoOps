from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from qdrant_client import AsyncQdrantClient

from autoops.api.main import create_app
from autoops.config import Settings
from autoops.profiles import ProfileRegistry
from autoops.services import Overrides, Services
from tests.fakes import FakeDocker, FakeHTTP, FakeOpenAI, FakePrometheus

ROOT = Path(__file__).resolve().parents[1]
REAL_PROJECTS = ROOT / "projects"
PROJECTS = Path(__file__).resolve().parent / "fixtures" / "projects"  # fixed test profile

SEED_REDIS = """---
title: Redis OOM took down the product cache
project: demo-target
service: redis
category: resource_exhaustion
tags: [redis, oom, maxmemory]
---
# Redis OOM

## Symptoms
API returned 500 errors: "OOM command not allowed when used memory > 'maxmemory'".
RedisMemoryHigh fired.

## Root cause
Redis hit maxmemory with the noeviction policy.

## Resolution
Flushed the cache keys (flush_redis_keys) and verified writes succeed.
"""

SEED_PG = """---
title: Postgres connection exhaustion
project: demo-target
service: postgres
category: resource_exhaustion
tags: [postgres, connections]
---
## Symptoms
too many clients already; PostgresConnectionsHigh.

## Root cause
Leaked idle connections filled max_connections.

## Resolution
Terminated idle connections with kill_idle_pg_connections.
"""


@pytest.fixture
def registry() -> ProfileRegistry:
    return ProfileRegistry.load_dir(PROJECTS)


@pytest.fixture
def knowledge_dir(tmp_path: Path) -> Path:
    d = tmp_path / "postmortems"
    d.mkdir()
    (d / "redis-oom.md").write_text(SEED_REDIS)
    (d / "pg-conn.md").write_text(SEED_PG)
    return d


@pytest.fixture
def chaos_dir(tmp_path: Path) -> Path:
    d = tmp_path / "scenarios"
    d.mkdir()
    (d / "redis-down.yaml").write_text(
        """name: redis-down
title: Redis down
description: Stops redis.
project: demo-target
expected_alerts: [RedisDown]
expected_fix: start_container
inject:
  - { type: exec, service: redis, cmd: ["redis-cli", "INFO"] }
  - { type: stop_container, service: redis }
  - { type: sleep, seconds: 0 }
recover:
  - { type: start_container, service: redis }
"""
    )
    return d


@dataclass
class Harness:
    client: httpx.AsyncClient
    services: Services
    docker: FakeDocker
    prom: FakePrometheus
    http: FakeHTTP
    openai: FakeOpenAI | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    async def idle(self, timeout: float = 20) -> None:
        assert self.services.runner is not None
        await self.services.runner.wait_idle(timeout)

    async def detail(self, incident_id: str) -> dict[str, Any]:
        r = await self.client.get(f"/incidents/{incident_id}")
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def settings_factory(
    tmp_path: Path, knowledge_dir: Path, chaos_dir: Path
) -> Callable[..., Settings]:
    def make(**kwargs: Any) -> Settings:
        base: dict[str, Any] = {
            "database_url": f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
            "projects_dir": PROJECTS,
            "knowledge_dir": knowledge_dir,
            "chaos_dir": chaos_dir,
            "docker_events_enabled": False,
            "service_monitor_interval_seconds": 0,
            "verification_timeout_seconds": 1,
            "verification_poll_seconds": 0.05,
            "verification_settle_seconds": 0,
            "pr_watch_interval_seconds": 0,
            "openai_api_key": "",
            # v2 detectors / network joins are tested explicitly; keep them off elsewhere
            "log_watch_enabled": False,
            "health_probe_enabled": False,
            "auto_join_networks": False,
        }
        base.update(kwargs)
        return Settings(_env_file=None, **base)  # type: ignore[call-arg]

    return make


@pytest.fixture
def harness_factory(
    settings_factory: Callable[..., Settings], registry: ProfileRegistry
) -> Callable[..., Any]:
    async def build(
        openai: FakeOpenAI | None = None,
        docker: FakeDocker | None = None,
        prometheus: bool = True,
        **settings_kwargs: Any,
    ) -> AsyncIterator[Harness]:
        if openai is not None:
            settings_kwargs.setdefault("openai_api_key", "sk-test")
        settings = settings_factory(**settings_kwargs)
        fake_docker = docker or FakeDocker.for_profile(registry.get("demo-target"))  # type: ignore[arg-type]
        prom = FakePrometheus()
        http = FakeHTTP()
        overrides = Overrides(
            docker=fake_docker,
            prometheus=prom.tool() if prometheus else None,
            qdrant=AsyncQdrantClient(":memory:"),
            llm_client_factory=(lambda *_a: openai) if openai is not None else None,
            http=http.client(),
        )
        app = create_app(settings, overrides)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test/api") as client:
                yield Harness(client, app.state.services, fake_docker, prom, http, openai)

    return build


@pytest.fixture
async def harness(harness_factory: Callable[..., Any]) -> AsyncIterator[Harness]:
    async for h in harness_factory():
        yield h


@pytest.fixture
async def client(harness: Harness) -> httpx.AsyncClient:
    return harness.client


async def wait_for(
    predicate: Callable[[], Any], timeout: float = 10, interval: float = 0.02
) -> Any:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        if loop.time() > deadline:
            raise TimeoutError("condition not met")
        await asyncio.sleep(interval)


@pytest.fixture
def lite_factory(
    settings_factory: Callable[..., Settings], registry: ProfileRegistry, tmp_path: Path
) -> Callable[..., Any]:
    """Lite mode for real: default SQLite database + embedded Qdrant under a data dir, no
    Prometheus. Docker and outbound HTTP are fakes. Use as ``async with lite_factory() as h``."""
    import contextlib

    @contextlib.asynccontextmanager
    async def build(
        data_dir: Path | None = None, docker: FakeDocker | None = None, **settings_kwargs: Any
    ) -> AsyncIterator[Harness]:
        settings = settings_factory(
            data_dir=data_dir or tmp_path / "data",
            database_url="",
            qdrant_url="",
            prometheus_url="",
            **settings_kwargs,
        )
        fake_docker = docker or FakeDocker.for_profile(registry.get("demo-target"))  # type: ignore[arg-type]
        http = FakeHTTP()
        overrides = Overrides(docker=fake_docker, http=http.client())
        app = create_app(settings, overrides)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test/api") as client:
                yield Harness(client, app.state.services, fake_docker, FakePrometheus(), http)

    return build
