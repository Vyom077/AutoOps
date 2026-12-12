from __future__ import annotations

import copy

from tests.test_alerts_api import am_payload


async def test_projects_crud(harness):
    c = harness.client
    projects = (await c.get("/projects")).json()
    assert [p["project"] for p in projects] == ["demo-target"]
    demo = projects[0]
    assert demo["enabled"] is True and demo["mode_override"] is None
    assert demo["repository"]["token_set"] is False
    assert "token" not in demo["repository"]

    new = copy.deepcopy(demo)
    new["project"] = "shop2"
    new["repository"]["token"] = "ghp_secret"
    r = await c.post("/projects", json=new)
    assert r.status_code == 201, r.text
    assert r.json()["repository"]["token_set"] is True
    assert "ghp_secret" not in r.text
    assert (await c.post("/projects", json=new)).status_code == 409

    # PUT without token keeps it; mode override + disable
    upd = copy.deepcopy(new)
    del upd["repository"]["token"]
    upd["enabled"] = False
    upd["mode_override"] = "autonomous"
    r = await c.put("/projects/shop2", json=upd)
    assert r.status_code == 200
    body = r.json()
    assert body["repository"]["token_set"] is True
    assert (body["enabled"], body["mode_override"]) == (False, "autonomous")
    assert (await c.put("/projects/nope", json=upd)).status_code == 404

    bad = copy.deepcopy(demo)
    bad["project"] = "bad"
    bad["remediation"] = [{"action": "rm_rf", "targets": ["api"], "approval": "auto"}]
    assert (await c.post("/projects", json=bad)).status_code == 422

    assert (await c.delete("/projects/shop2")).status_code == 204
    assert (await c.get("/projects/shop2")).status_code == 404
    assert (await c.delete("/projects/shop2")).status_code == 404


async def test_deleted_seed_project_is_not_reseeded(harness):
    h = harness
    await h.client.delete("/projects/demo-target")
    await h.services.projects.load()
    assert h.services.projects.get("demo-target") is None


async def test_service_status_and_logs(harness):
    h = harness
    h.docker.containers["demo-target-redis"].state = "exited"
    h.docker.logs_by_name["demo-target-api"] = [f"line {i}" for i in range(10)]
    await h.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    await h.idle()
    statuses = {
        s["service"]: s for s in (await h.client.get("/projects/demo-target/services")).json()
    }
    assert set(statuses) == {"web", "api", "postgres", "redis", "qdrant"}
    assert statuses["redis"]["state"] == "exited"
    assert statuses["redis"]["open_incidents"] == 1
    api = statuses["api"]
    assert api["state"] == "running" and api["health"] == "none"
    assert api["cpu_percent"] == 1.5 and api["uptime_seconds"] > 0
    del h.docker.containers["demo-target-web"]
    statuses = {
        s["service"]: s for s in (await h.client.get("/projects/demo-target/services")).json()
    }
    assert statuses["web"]["state"] == "missing"

    logs = (
        await h.client.get("/projects/demo-target/services/api/logs", params={"tail": 3})
    ).json()
    assert logs == {"lines": ["line 7", "line 8", "line 9"]}
    assert (await h.client.get("/projects/demo-target/services/zzz/logs")).status_code == 404


async def test_discover_and_compose_projects(harness):
    h = harness
    h.docker.add(
        "blog-db-1",
        image="postgres:17",
        labels={"com.docker.compose.project": "blog", "com.docker.compose.service": "db"},
    )
    h.docker.add(
        "blog-app-1",
        image="ghcr.io/me/blog:1.2",
        labels={"com.docker.compose.project": "blog", "com.docker.compose.service": "app"},
    )
    h.docker.add(
        "blog-cache-1",
        image="redis:7",
        labels={"com.docker.compose.project": "blog", "com.docker.compose.service": "cache"},
    )
    projects = (await h.client.get("/docker/compose-projects")).json()
    assert {"name": "blog", "containers": 3} in projects
    assert {"name": "demo-target", "containers": 5} in projects

    draft = (await h.client.post("/projects/discover", json={"compose_project": "blog"})).json()
    assert draft["project"] == "blog" and draft["compose_project"] == "blog"
    types = {n: s["type"] for n, s in draft["services"].items()}
    assert types == {"app": "app", "cache": "redis", "db": "postgres"}
    actions = {(r["action"], tuple(r["targets"]), r["approval"]) for r in draft["remediation"]}
    assert ("restart_container", ("app",), "auto") in actions
    assert ("flush_redis_keys", ("cache",), "human") in actions
    # the draft is valid input for POST /projects
    assert (await h.client.post("/projects", json=draft)).status_code == 201
    missing = await h.client.post("/projects/discover", json={"compose_project": "none"})
    assert missing.status_code == 404
