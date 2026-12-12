from __future__ import annotations

import time

from autoops.watchers.docker_events import DockerEventsWatcher, classify
from tests.conftest import wait_for


def die(name: str, code: str = "1", **attrs) -> dict:
    return {
        "Type": "container",
        "Action": "die",
        "time": int(time.time()),
        "Actor": {"Attributes": {"name": name, "exitCode": code, **attrs}},
    }


def test_classify():
    assert classify(die("x", "0")) is None
    assert classify(die("x", "137"))[0] == "ContainerDied"
    assert classify({"Action": "oom", "Actor": {"Attributes": {}}})[0] == "ContainerOOMKilled"
    unhealthy = {"Action": "health_status: unhealthy", "Actor": {"Attributes": {}}}
    assert classify(unhealthy)[0] == "ContainerUnhealthy"
    assert classify({"Action": "health_status: healthy", "Actor": {"Attributes": {}}}) is None
    assert classify({"Action": "start", "Actor": {"Attributes": {}}}) is None
    assert classify({"Type": "network", "Action": "die"}) is None


async def test_watcher_filters_and_dedupes(harness):
    h = harness
    calls = []

    async def ingest(alerts, group_only):
        calls.append((alerts[0], group_only))

    w = DockerEventsWatcher(
        h.docker, lambda: h.services.projects.registry, ingest, h.services.disruptions, lambda: 10
    )
    assert not await w.handle(die("some-other-container"))
    assert not await w.handle(die("demo-target-api", "0"))
    h.services.disruptions.mark("demo-target-web")
    assert not await w.handle(die("demo-target-web"))
    # compose labels also identify the service
    assert await w.handle(
        die(
            "renamed",
            "2",
            **{"com.docker.compose.project": "demo-target", "com.docker.compose.service": "qdrant"},
        )
    )
    assert calls[-1][0].service == "qdrant"
    assert await w.handle(die("demo-target-api", "137"))
    alert, group_only = calls[-1]
    assert (alert.source, alert.name, alert.project, alert.service) == (
        "docker_events", "ContainerDied", "demo-target", "api",
    )  # fmt: skip
    assert alert.labels["exit_code"] == "137" and not group_only
    # a second crash inside the window is a recurrence: it still opens an incident
    await w.handle(die("demo-target-api", "137"))
    alert, group_only = calls[-1]
    assert not group_only and alert.labels["recurrence"] == "true"
    # health-check flaps inside the window only join an open incident
    unhealthy = die("demo-target-api") | {"Action": "health_status: unhealthy"}
    assert await w.handle(unhealthy)
    assert calls[-1][1] is False
    assert await w.handle(unhealthy)
    assert calls[-1][1] is True


async def test_watcher_creates_incidents_end_to_end(harness_factory):
    async for h in harness_factory(docker_events_enabled=True):
        h.docker.emit(die("demo-target-api", "1"))
        incidents = await wait_for(lambda h=h: _incidents(h))
        assert incidents[0]["source"] == "docker_events"
        assert incidents[0]["alert_name"] == "ContainerDied"
        await h.idle()
        # repeat inside the window only groups into the open incident
        h.docker.emit(die("demo-target-api", "1"))
        await wait_for(lambda h=h: _count(h, 2))
        assert len(await _incidents(h)) == 1


async def _incidents(h):
    return (await h.client.get("/incidents")).json()


async def _count(h, n):
    items = await _incidents(h)
    return items and items[0]["alert_count"] == n


async def test_chaos_lab(harness):
    h = harness
    scenarios = (await h.client.get("/chaos/scenarios")).json()
    assert scenarios == [
        {
            "name": "redis-down",
            "title": "Redis down",
            "description": "Stops redis.",
            "project": "demo-target",
            "expected_alerts": ["RedisDown"],
            "expected_fix": "start_container",
        }
    ]
    r = await h.client.post("/chaos/scenarios/redis-down/run")
    assert r.status_code == 200 and set(r.json()) == {"run_id", "started_at"}
    await h.services.chaos.wait()
    assert ("stop", "demo-target-redis") in h.docker.calls
    assert any(c[0] == "exec" and c[1] == "demo-target-redis" for c in h.docker.calls)
    assert h.docker.containers["demo-target-redis"].state == "exited"

    assert (await h.client.post("/chaos/scenarios/redis-down/recover")).json() == {"ok": True}
    assert h.docker.containers["demo-target-redis"].state == "running"
    audit = (await h.client.get("/audit")).json()
    assert [a for a in audit if a["action"] == "chaos" and a["actor"] == "user"]
    assert (await h.client.post("/chaos/scenarios/nope/run")).status_code == 404
    assert (await h.client.post("/chaos/scenarios/nope/recover")).status_code == 404


async def test_chaos_step_types(harness, chaos_dir):
    h = harness
    (chaos_dir / "mixed.yaml").write_text(
        """name: mixed
project: demo-target
inject:
  - { type: kill_container, service: api }
  - { type: restart_container, service: web }
  - { type: set_env_and_recreate, service: api, env: {FOO: bar} }
  - { type: http_load, url: "http://demo-target-api:8000/products", rps: 3, seconds: 1 }
recover:
  - { type: bogus }
"""
    )
    await h.client.post("/chaos/scenarios/mixed/run")
    await h.services.chaos.wait()
    assert ("kill", "demo-target-api") in h.docker.calls
    assert h.docker.containers["demo-target-api"].env == {"FOO": "bar"}
    loads = [r for r in h.http.requests if r.url.path == "/products"]
    assert len(loads) == 3
    assert (await h.client.post("/chaos/scenarios/mixed/recover")).json() == {"ok": False}


async def test_scenarios_follow_a_renamed_project(harness):
    """The scenarios are written for the Compose project `demo-target`. A user may name the profile
    anything (seen live: `demo-e-commerce`): the scenario must still find it, act on its
    containers, and its incidents must be linked to the run."""
    h = harness
    profile = (await h.client.get("/projects/demo-target")).json()
    assert profile["compose_project"] == "demo-target"
    assert (await h.client.delete("/projects/demo-target")).status_code == 204
    profile["project"] = "demo-e-commerce"
    assert (await h.client.post("/projects", json=profile)).status_code == 201

    [scenario] = (await h.client.get("/chaos/scenarios")).json()
    assert scenario["project"] == "demo-e-commerce"  # the dashboard matches incidents on this

    run = (await h.client.post("/chaos/scenarios/redis-down/run")).json()
    await h.services.chaos.wait()
    assert ("stop", "demo-target-redis") in h.docker.calls  # the renamed profile's container

    r = await h.client.post(
        "/webhooks/alertmanager",
        json={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "RedisDown",
                        "severity": "critical",
                        "project": "demo-e-commerce",
                        "service": "redis",
                    },
                    "annotations": {},
                    "startsAt": "2026-11-02T10:00:00Z",
                }
            ],
        },
    )
    inc = (await h.client.get(f"/incidents/{r.json()['results'][0]['incident_id']}")).json()
    assert inc["labels"]["chaos_run_id"] == run["run_id"]
    latest = (await h.client.get("/chaos/runs")).json()[0]
    assert latest["project"] == "demo-e-commerce"
