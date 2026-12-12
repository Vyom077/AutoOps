"""REST endpoints from docs/API.md."""

from __future__ import annotations

import asyncio

from autoops.events import EventBus
from tests.conftest import wait_for
from tests.test_alerts_api import am_payload

INCIDENT_KEYS = {
    "id", "title", "alert_name", "project", "service", "severity", "status", "source",
    "summary", "description", "labels", "annotations", "alert_count", "started_at",
    "created_at", "updated_at", "resolved_at", "mttr_seconds", "resolved_by",
}  # fmt: skip


async def test_health_and_catalog(client):
    health = (await client.get("/health")).json()
    assert health == {
        "status": "ok",
        "version": health["version"],
        "docker": True,
        "llm": "offline",
        "qdrant": True,
        "prometheus": True,
        "lite": True,
        "llm_mode": "off",
        "llm_providers": [],
        "pr_watch_interval_seconds": 0,
        "git_webhook_enabled": False,
    }
    catalog = (await client.get("/catalog/actions")).json()
    names = {c["action"]: c for c in catalog}
    assert set(names) == {
        "restart_container", "start_container", "stop_container", "flush_redis_keys",
        "kill_idle_pg_connections", "kill_idle_mysql_connections", "kill_slow_mongo_operations",
        "scale_service", "rollback_image", "open_pull_request", "noop_escalate",
    }  # fmt: skip
    assert names["stop_container"]["risk"] == "high"
    assert set(names["flush_redis_keys"]) == {"action", "description", "params_schema", "risk"}


async def test_cors(client):
    r = await client.options(
        "/incidents",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
    )
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000"


async def test_manual_incident_and_detail_shape(harness):
    h = harness
    r = await h.client.post(
        "/incidents/manual",
        json={
            "title": "Checkout slow",
            "project": "demo-target",
            "service": "api",
            "severity": "warning",
            "description": "users report slowness",
        },
    )
    assert r.status_code == 200, r.text
    inc = r.json()
    assert set(inc) == INCIDENT_KEYS
    assert inc["source"] == "manual"
    await h.idle()
    d = await h.detail(inc["id"])
    assert set(d) == INCIDENT_KEYS | {
        "steps", "rca", "actions", "similar_postmortems", "postmortem_id",
    }  # fmt: skip
    step = d["steps"][0]
    assert set(step) == {
        "id", "incident_id", "agent", "title", "status", "started_at", "finished_at",
        "summary", "evidence", "model", "tokens", "run",
    }  # fmt: skip
    action = d["actions"][0]
    assert set(action) == {
        "id", "incident_id", "action", "target", "params", "reason", "risk", "approval",
        "status", "dry_run", "result", "decided_by", "decided_at", "executed_at", "created_at",
        "run",
    }  # fmt: skip
    assert set(d["rca"]) == {
        "root_cause", "explanation", "confidence", "category", "affected_services",
        "evidence_refs",
    }  # fmt: skip
    assert (
        await h.client.post("/incidents/manual", json={"title": "x", "project": "nope"})
    ).status_code == 404


async def test_incident_filters(harness):
    h = harness
    await h.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    await h.client.post(
        "/webhooks/generic",
        json={"name": "DiskFull", "project": "demo-target", "service": "api", "severity": "info"},
    )
    await h.idle()
    assert len((await h.client.get("/incidents", params={"severity": "info"})).json()) == 1
    assert len((await h.client.get("/incidents", params={"q": "diskfull"})).json()) == 1
    assert len((await h.client.get("/incidents", params={"limit": 1, "offset": 1})).json()) == 1
    assert len((await h.client.get("/incidents", params={"project": "other"})).json()) == 0
    assert (await h.client.get("/incidents/missing")).status_code == 404


async def test_resolve_escalate_and_reinvestigate(harness):
    h = harness
    r = await h.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    incident_id = r.json()["results"][0]["incident_id"]
    await h.idle()

    d = (await h.client.post(f"/incidents/{incident_id}/investigate")).json()
    assert d["status"] in ("open", "investigating")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "awaiting_approval"
    # the detail shows only the latest run; the first run's actions were superseded
    assert {a["run"] for a in d["actions"]} == {2}
    assert {s["run"] for s in d["steps"]} == {2}
    assert [a["status"] for a in d["actions"]].count("awaiting_approval") == 1
    rejected = (await h.client.get("/actions", params={"status": "rejected"})).json()
    assert rejected and {a["run"] for a in rejected} == {1}
    assert "superseded" in rejected[0]["result"]

    r = await h.client.post(f"/incidents/{incident_id}/resolve", json={"note": "fixed by hand"})
    assert r.status_code == 200
    assert r.json()["status"] == "resolved" and r.json()["resolved_by"] == "human"
    d = await wait_for(lambda: _with_postmortem(h, incident_id))
    assert all(a["status"] != "awaiting_approval" for a in d["actions"])

    r = await h.client.post(
        "/webhooks/generic", json={"name": "Other", "project": "demo-target", "service": "api"}
    )
    other = r.json()["results"][0]["incident_id"]
    await h.idle()
    r = await h.client.post(f"/incidents/{other}/escalate", json={"note": "call DBA"})
    assert r.json()["status"] == "escalated"
    audit = (await h.client.get("/audit", params={"incident_id": other})).json()
    assert any(a["action"] == "escalate" and a["actor"] == "user" for a in audit)


async def _with_postmortem(h, incident_id):
    d = await h.detail(incident_id)
    return d if d["postmortem_id"] else None


async def test_settings_secrets_are_write_only(client):
    s = (await client.get("/settings")).json()
    assert s["mode"] == "approval"
    assert s["llm"]["api_key_set"] is False
    assert s["llm"]["provider"] == "openai"
    assert set(s["integrations"]) == {
        "slack_webhook_set",
        "slack_channel",
        "github_token_set",
        "gitlab_token_set",
        "github_token_source",
        "gitlab_token_source",
    }

    r = await client.put(
        "/settings",
        json={
            "mode": "autonomous",
            "max_auto_actions_per_hour": 3,
            "llm": {"api_key": "sk-secret", "model_fast": "gpt-x", "api_key_set": False},
            "integrations": {
                "slack_webhook": "https://hooks.slack.test/x",
                "slack_channel": "#ops",
            },
        },
    )
    assert r.status_code == 200, r.text
    body = r.text
    assert "sk-secret" not in body and "hooks.slack.test" not in body
    s = r.json()
    assert s["mode"] == "autonomous" and s["max_auto_actions_per_hour"] == 3
    assert s["llm"]["api_key_set"] is True and s["llm"]["model_fast"] == "gpt-x"
    assert s["integrations"]["slack_webhook_set"] is True
    assert s["integrations"]["slack_channel"] == "#ops"
    assert (await client.get("/health")).json()["llm"] == "openai"

    # omitted keeps, empty string clears
    s = (await client.put("/settings", json={"llm": {"temperature": 0.5}})).json()
    assert s["llm"]["api_key_set"] is True and s["llm"]["temperature"] == 0.5
    s = (await client.put("/settings", json={"llm": {"api_key": ""}})).json()
    assert s["llm"]["api_key_set"] is False

    assert (await client.put("/settings", json={"mode": "yolo"})).status_code == 422
    audit = (await client.get("/audit")).json()
    entry = next(a for a in audit if a["action"] == "settings_update" and "openai" in a["detail"])
    assert "sk-secret" not in entry["detail"]


async def test_settings_persist_in_db(harness):
    h = harness
    await h.client.put("/settings", json={"verification_timeout_seconds": 42})
    reloaded = await h.services.settings_store.load()
    assert reloaded.verification_timeout_seconds == 42


async def test_test_llm_and_models_offline(client):
    r = (await client.post("/settings/test-llm")).json()
    assert r["ok"] is False and r["error"] and r["model"] == "gpt-6-luna"
    assert (await client.get("/settings/models")).json() == []


async def test_slack_notification_on_awaiting_approval(harness):
    h = harness
    await h.client.put(
        "/settings", json={"integrations": {"slack_webhook": "https://hooks.slack.test/x"}}
    )
    await h.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    await h.idle()
    slack = [r for r in h.http.requests if r.url.host == "hooks.slack.test"]
    assert slack and b"Approval needed" in slack[0].content


async def test_stats_shape(client):
    s = (await client.get("/stats", params={"days": 3})).json()
    assert s["open_incidents"] == 0
    assert s["mttr_seconds_avg"] is None
    assert s["by_severity"] == {"critical": 0, "warning": 0, "info": 0}
    assert len(s["timeseries"]) == 3
    assert set(s["timeseries"][0]) == {"date", "incidents", "resolved", "mttr_seconds_avg"}


async def test_event_bus_stream():
    bus = EventBus()
    stream = bus.stream(ping_seconds=0.05)
    assert await anext(stream) == "event: ping\ndata: {}\n\n"
    nxt = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    bus.publish("incident.created", {"id": "1"})
    assert await nxt == 'event: incident.created\ndata: {"id": "1"}\n\n'
    assert await anext(stream) == "event: ping\ndata: {}\n\n"  # idle ping
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_sse_publishes_graph_events(harness):
    h = harness
    queue = h.services.bus.subscribe()
    await h.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    await h.idle()
    types = set()
    while not queue.empty():
        types.add(queue.get_nowait().type)
    assert {
        "incident.created",
        "incident.updated",
        "step.updated",
        "action.updated",
        "rca.ready",
    } <= types


async def test_service_monitor_publishes_health(harness):
    from autoops.watchers.service_monitor import ServiceMonitor

    h = harness
    queue = h.services.bus.subscribe()
    monitor = ServiceMonitor(
        h.docker,
        lambda: h.services.projects.registry,
        h.services.bus,
        h.services.open_incident_counts,
        interval=1,
    )
    assert await monitor.tick() == 5
    event = queue.get_nowait()
    assert event.type == "service.health"
    assert set(event.data) >= {
        "project",
        "service",
        "container",
        "state",
        "health",
        "restart_count",
    }


async def test_llm_online_helpers(harness_factory):
    from tests.fakes import FakeOpenAI

    async for h in harness_factory(openai=FakeOpenAI()):
        r = (await h.client.post("/settings/test-llm")).json()
        assert r["ok"] is True and r["model"] == "gpt-6-luna"
        models = (await h.client.get("/settings/models")).json()
        assert models == [{"id": "gpt-6-luna"}, {"id": "gpt-6-sol"}]
