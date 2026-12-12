"""Lite mode: SQLite + embedded Qdrant + durable LangGraph checkpoints, no Prometheus."""

from __future__ import annotations

import logging
from pathlib import Path

from qdrant_client import AsyncQdrantClient

from autoops.config import Settings
from autoops.db import Database, sqlite_file
from autoops.settings_store import SettingsIn
from tests.fakes import FakeDocker
from tests.test_alerts_api import am_payload


def test_default_settings_are_lite(tmp_path: Path):
    s = Settings(_env_file=None, data_dir=tmp_path / "d")  # type: ignore[call-arg]
    assert s.database_url == f"sqlite+aiosqlite:///{(tmp_path / 'd' / 'autoops.db').resolve()}"
    assert s.qdrant_url == "" and s.prometheus_url == ""
    assert s.embedded_qdrant and s.is_sqlite and s.lite
    assert s.qdrant_path == tmp_path / "d" / "qdrant"
    assert sqlite_file(s.database_url) == (tmp_path / "d" / "autoops.db").resolve()


def test_full_mode_settings(tmp_path: Path):
    s = Settings(  # type: ignore[call-arg]
        _env_file=None,
        data_dir=tmp_path,
        database_url="postgresql+asyncpg://u:p@db/autoops",
        qdrant_url="http://qdrant:6333",
        prometheus_url="http://prometheus:9090",
    )
    assert not s.lite and not s.is_sqlite and not s.embedded_qdrant
    assert sqlite_file("sqlite+aiosqlite://") is None


async def test_sqlite_pragmas(tmp_path: Path):
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'x.db'}")
    await db.create_all()
    async with db.engine.connect() as conn:
        from sqlalchemy import text

        assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
        assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar() == 30_000
    await db.dispose()


async def test_sqlite_survives_concurrent_writers(lite_factory):
    """Several background tasks write at once (alerts, steps, audit): nothing may fail."""
    import asyncio

    from autoops.audit import audit

    async with lite_factory() as h:
        await asyncio.gather(*(audit(h.services.db, "system", f"t{i}", "", "x") for i in range(60)))
        r = await h.client.get("/audit", params={"limit": 200})
        assert len(r.json()) >= 60


async def test_lite_startup_end_to_end(lite_factory, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="autoops.services")
    async with lite_factory(mode="autonomous") as h:
        data = tmp_path / "data"
        assert (data / "autoops.db").exists()
        assert (data / "qdrant").is_dir()
        assert any("LITE mode" in r.getMessage() for r in caplog.records)
        assert h.services.prometheus is None
        assert isinstance(h.services.qdrant, AsyncQdrantClient)

        health = (await h.client.get("/health")).json()
        assert health["lite"] is True
        assert health["prometheus"] == "not configured"
        assert health["qdrant"] is True and health["docker"] is True

        # seed postmortems were indexed into the embedded Qdrant
        assert (await h.services.knowledge.count()) == 2
        name = h.services.knowledge.collection_for(h.services.knowledge.embedder)
        assert (await h.services.qdrant.count(name, exact=True)).count == 2

        h.docker.containers["demo-target-redis"].state = "exited"
        r = await h.client.post(
            "/webhooks/alertmanager",
            json=am_payload(alertname="RedisDown", project="demo-target", service="redis"),
        )
        incident_id = r.json()["results"][0]["incident_id"]
        await h.idle()
        d = await h.detail(incident_id)
        assert d["status"] == "resolved", [(s["agent"], s["summary"]) for s in d["steps"]]
        assert d["actions"][0]["action"] == "start_container"
        agents = [s["agent"] for s in d["steps"]]
        for agent in ("triage", "logs", "metrics", "rca", "planner", "executor", "postmortem"):
            assert agent in agents
        assert all(s["status"] in ("completed", "skipped") for s in d["steps"])
        metrics = next(s for s in d["steps"] if s["agent"] == "metrics")
        assert (
            "No Prometheus is configured" in metrics["summary"]
        )  # skipped cleanly, said accurately

        # the postmortem is in SQLite and in the embedded Qdrant
        assert d["postmortem_id"]
        assert (await h.services.qdrant.count(name, exact=True)).count == 3
        found = (
            await h.client.post("/postmortems/search", json={"query": "RedisDown redis"})
        ).json()
        assert d["postmortem_id"] in [m["postmortem_id"] for m in found]


async def test_pending_approval_survives_a_restart(lite_factory, registry, caplog):
    """App 1 pauses at the approval gate; app 2 starts on the same data dir; approve -> executed."""
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    caplog.set_level(logging.WARNING, logger="autoops.graph.runner")

    def docker() -> FakeDocker:
        d = FakeDocker.for_profile(registry.get("demo-target"))  # type: ignore[arg-type]
        d.containers["demo-target-redis"].state = "exited"
        return d

    async with lite_factory(docker=docker()) as first:
        r = await first.client.post(
            "/webhooks/alertmanager",
            json=am_payload(alertname="RedisDown", project="demo-target", service="redis"),
        )
        incident_id = r.json()["results"][0]["incident_id"]
        await first.idle()
        d = await first.detail(incident_id)
        assert d["status"] == "awaiting_approval"
        action_id = d["actions"][0]["id"]
        assert d["actions"][0]["status"] == "awaiting_approval"
        assert not [c for c in first.docker.calls if c[0] in ("start", "restart")]

    # a brand new app on the same DATA_DIR (fresh in-memory state everywhere)
    new_docker = docker()
    async with lite_factory(docker=new_docker) as second:
        assert isinstance(second.services.runner.checkpointer, AsyncSqliteSaver)
        d = await second.detail(incident_id)
        assert d["status"] == "awaiting_approval"
        r = await second.client.post(f"/incidents/{incident_id}/actions/{action_id}/approve")
        assert r.status_code == 200, r.text
        await second.idle()
        d = await second.detail(incident_id)
        assert d["status"] == "resolved", [(s["agent"], s["summary"]) for s in d["steps"]]
        assert d["actions"][0]["status"] == "succeeded"
        assert ("start", "demo-target-redis") in new_docker.calls
    # the graph was resumed from the SQLite checkpoint, not rebuilt from the database
    assert not [r for r in caplog.records if "no paused graph" in r.getMessage()]


async def test_runtime_settings_persist_across_restart(lite_factory):
    async with lite_factory() as h:
        await h.services.settings_store.update(SettingsIn(mode="autonomous"))
    async with lite_factory() as h:
        assert h.services.settings.mode.value == "autonomous"
