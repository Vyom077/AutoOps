"""Dashboard integration additions: /actions, status=active, PATCH settings, event ordering,
chaos correlation, hourly stats, per-project GitHub token, SSE over HTTP."""

from __future__ import annotations

import re

from qdrant_client import AsyncQdrantClient
from starlette.testclient import TestClient

from autoops.api.main import create_app
from autoops.services import Overrides
from tests.fakes import FakeDocker, FakeHTTP, FakePrometheus
from tests.test_alerts_api import am_payload


async def _fire(h, service="redis", alertname="RedisMemoryHigh"):
    r = await h.client.post(
        "/webhooks/alertmanager",
        json=am_payload(alertname=alertname, project="demo-target", service=service),
    )
    return r.json()["results"][0]["incident_id"]


async def test_actions_inbox(harness):
    h = harness
    incident_id = await _fire(h)
    await h.idle()
    inbox = (await h.client.get("/actions", params={"status": "awaiting_approval"})).json()
    assert len(inbox) == 1
    item = inbox[0]
    assert item["incident_id"] == incident_id
    assert item["action"] == "flush_redis_keys"
    assert (item["incident_severity"], item["project"], item["service"]) == (
        "critical",
        "demo-target",
        "redis",
    )
    assert item["incident_title"].startswith("[demo-target/redis]")
    everything = await h.client.get("/actions", params={"status": "awaiting_approval,proposed"})
    assert len(everything.json()) == 2
    assert (await h.client.get("/actions", params={"project": "other"})).json() == []


async def test_incident_status_active_and_lists(harness):
    h = harness
    open_id = await _fire(h)
    await h.idle()
    closed_id = await _fire(h, service="api", alertname="ServiceDown")
    await h.idle()
    await h.client.post(f"/incidents/{closed_id}/resolve")
    active = (await h.client.get("/incidents", params={"status": "active"})).json()
    assert [i["id"] for i in active] == [open_id]
    both = (
        await h.client.get("/incidents", params={"status": "resolved,awaiting_approval"})
    ).json()
    assert {i["id"] for i in both} == {open_id, closed_id}


async def test_settings_patch_and_partial_put(client):
    await client.put("/settings", json={"llm": {"api_key": "sk-1", "model_code": "code-x"}})
    s = (await client.patch("/settings", json={"llm": {"model_fast": "fast-y"}})).json()
    assert s["llm"]["model_fast"] == "fast-y"
    assert s["llm"]["model_code"] == "code-x"  # sibling kept (deep merge)
    assert s["llm"]["api_key_set"] is True  # omitted secret kept
    s = (await client.put("/settings", json={"integrations": {"slack_channel": "#x"}})).json()
    assert s["integrations"]["slack_channel"] == "#x" and s["llm"]["model_fast"] == "fast-y"
    s = (await client.patch("/settings", json={})).json()
    assert s["mode"] == "approval"


async def test_similar_postmortems_set_before_knowledge_step_completes(harness):
    h = harness
    queue = h.services.bus.subscribe()
    incident_id = await _fire(h)
    await h.idle()
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    k = next(
        i
        for i, e in enumerate(events)
        if e.type == "step.updated"
        and e.data["agent"] == "knowledge"
        and e.data["status"] == "completed"
    )
    later = [e.type for e in events[k + 1 :]]
    assert "incident.updated" in later
    # the incident.updated that follows the knowledge step carries the stored matches
    d = await h.detail(incident_id)
    assert d["similar_postmortems"]


async def test_chaos_correlation_and_runs(harness):
    h = harness
    run = (await h.client.post("/chaos/scenarios/redis-down/run")).json()
    await h.services.chaos.wait()
    incident_id = await _fire(h, alertname="RedisDown")
    await h.idle()
    inc = await h.detail(incident_id)
    assert inc["labels"]["scenario"] == "redis-down"
    assert inc["labels"]["chaos_run_id"] == run["run_id"]
    runs = (await h.client.get("/chaos/runs")).json()
    latest = runs[0]
    assert latest["run_id"] == run["run_id"]
    assert latest["scenario"] == "redis-down" and latest["status"] == "succeeded"
    assert latest["incident_ids"] == [incident_id]
    assert latest["finished_at"] is not None
    # manual incidents on the project are correlated too
    r = await h.client.post("/incidents/manual", json={"title": "x", "project": "demo-target"})
    assert r.json()["labels"]["chaos_run_id"] == run["run_id"]


async def test_chaos_run_links_to_the_open_incident_the_alert_joined(harness):
    """An alert for an incident that is already open is grouped into it, not a new incident. The
    Chaos Lab must still be able to find the incident its fault ended up in."""
    h = harness
    first = await _fire(h, alertname="RedisDown")  # open incident, before any chaos run
    await h.idle()
    assert "chaos_run_id" not in (await h.detail(first))["labels"]
    run = (await h.client.post("/chaos/scenarios/redis-down/run")).json()
    await h.services.chaos.wait()
    again = await _fire(h, alertname="RedisDown")
    assert again == first  # grouped, no new incident
    inc = await h.detail(first)
    assert inc["alert_count"] == 2
    assert inc["labels"]["chaos_run_id"] == run["run_id"]
    assert inc["labels"]["scenario"] == "redis-down"
    latest = (await h.client.get("/chaos/runs")).json()[0]
    assert latest["incident_ids"] == [first]


async def test_no_correlation_without_recent_run(harness):
    h = harness
    incident_id = await _fire(h)
    await h.idle()
    assert "scenario" not in (await h.detail(incident_id))["labels"]


async def test_stats_hourly_for_one_day(harness):
    h = harness
    await _fire(h)
    await h.idle()
    s = (await h.client.get("/stats", params={"days": 1})).json()
    assert len(s["timeseries"]) == 24
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:00:00Z", p["date"]) for p in s["timeseries"])
    assert s["timeseries"][-1]["incidents"] == 1
    weekly = (await h.client.get("/stats")).json()["timeseries"]
    assert len(weekly) == 7 and re.fullmatch(r"\d{4}-\d\d-\d\d", weekly[0]["date"])


async def test_per_project_github_token_with_global_fallback(harness):
    h = harness
    git = h.services.ctx.git
    profile = h.services.projects.get("demo-target")
    assert git(profile) is None  # no token anywhere
    await h.client.put("/settings", json={"integrations": {"github_token": "global-tok"}})
    assert git(profile)._headers["Authorization"] == "Bearer global-tok"
    body = (await h.client.get("/projects/demo-target")).json()
    body["repository"]["token"] = "project-tok"
    r = await h.client.put("/projects/demo-target", json=body)
    assert r.json()["repository"]["token_set"] is True and "project-tok" not in r.text
    profile = h.services.projects.get("demo-target")
    assert git(profile)._headers["Authorization"] == "Bearer project-tok"


def test_sse_endpoint_over_http(settings_factory, registry):
    settings = settings_factory(sse_ping_seconds=0.05)
    overrides = Overrides(
        docker=FakeDocker.for_profile(registry.get("demo-target")),
        prometheus=FakePrometheus().tool(),
        qdrant=AsyncQdrantClient(":memory:"),
        http=FakeHTTP().client(),
    )
    app = create_app(settings, overrides)
    with TestClient(app, base_url="http://testserver/api") as client:
        headers = {"Origin": "http://localhost:3000"}
        with client.stream("GET", "/events/stream", headers=headers) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            assert r.headers["access-control-allow-origin"] == "http://localhost:3000"
            lines = r.iter_lines()
            assert next(lines) == "event: ping"
            assert next(lines) == "data: {}"
