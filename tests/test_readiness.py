# ruff: noqa: B023
"""Readiness checklist and the harmless test incident."""

from __future__ import annotations

import httpx

from tests.conftest import wait_for
from tests.fakes import FakeDocker

REPO_API = "https://api.github.com/repos/datascience-spec/autoops-vyom"
API_URL = "http://demo-target-api:8000/health"
TRACE = ['  File "/app/app.py", line 3, in handler', "ValueError: boom"]
TREE = {"tree": [{"type": "blob", "path": "api/app.py"}, {"type": "blob", "path": "README.md"}]}

READY = {"log_watch_enabled": True, "log_watch_interval_seconds": 1000, "github_token": "ghp_test"}


def github(h, *, repo=True, branch=True, tree=None) -> None:
    def route(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/repos/datascience-spec/autoops-vyom")
        if not repo:
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "":
            return httpx.Response(200, json={"default_branch": "main"})
        if path.startswith("/branches/"):
            return httpx.Response(200 if branch else 404, json={})
        if path.startswith("/git/trees/"):
            return httpx.Response(200, json=tree or TREE)
        return httpx.Response(404, json={})

    h.http.routes[REPO_API] = route


def prepare(h) -> None:
    """Everything healthy: logs readable (one stack trace), metrics up, GitHub sees the repo."""
    h.docker.logs_by_name["demo-target-api"] = ["INFO started", *TRACE]
    h.prom.values['up{project="demo-target"}'] = 1
    github(h)


async def readiness(h) -> dict:
    r = await h.client.get("/projects/demo-target/readiness")
    assert r.status_code == 200, r.text
    body = r.json()
    for c in body["checks"]:
        if c["status"] != "ok":
            assert c["fix"], c  # every non-ok check says what to do
        assert c["detail"] and c["title"]
    return body


def by_id(body: dict) -> dict:
    return {c["id"]: c for c in body["checks"]}


async def test_healthy_project_is_ready(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        body = await readiness(h)
        checks = by_id(body)
        assert [c["id"] for c in body["checks"]] == [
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
        assert {k: c["status"] for k, c in checks.items()} == dict.fromkeys(checks, "ok"), checks
        assert body["ready"] is True and body["passed"] == body["total"] == 10
        assert "api/app.py" in checks["source_mapping"]["detail"]
        assert (await h.client.get("/projects/nope/readiness")).status_code == 404


async def test_lite_project_without_optional_parts_is_still_ready(harness_factory):
    async for h in harness_factory(prometheus=False, **READY):
        h.docker.logs_by_name["demo-target-api"] = ["INFO started"]
        h.services.ctx.projects.registry.profiles["demo-target"].repository = None
        body = await readiness(h)
        checks = by_id(body)
        assert checks["metrics"]["status"] == "skipped"
        assert checks["repository"]["status"] == "warn"
        assert checks["source_mapping"]["status"] == "skipped"
        assert body["ready"] is True and body["passed"] == 9


async def test_containers_missing(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        del h.docker.containers["demo-target-redis"]
        c = by_id(await readiness(h))["containers_found"]
        assert c["status"] == "warn" and "demo-target-redis" in c["detail"]
        assert c["action"] == "open_project"
        h.docker.containers.clear()
        body = await readiness(h)
        assert by_id(body)["containers_found"]["status"] == "fail" and body["ready"] is False
        assert by_id(body)["docker_logs"]["status"] == "skipped"


async def test_no_docker(harness_factory):
    async for h in harness_factory(**READY):
        h.services.docker = None
        c = by_id(await readiness(h))["containers_found"]
        assert c["status"] == "fail" and "docker.sock" in c["fix"]


async def test_logs_unreadable(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        h.docker.unreadable_logs.add("demo-target-web")
        c = by_id(await readiness(h))["docker_logs"]
        assert c["status"] == "fail" and "demo-target-web" in c["detail"]


def no_dns(h) -> None:
    def route(_request: httpx.Request) -> httpx.Response:
        me = h.docker.containers.get("autoops")
        if me is not None and "demo-target_default" in me.networks:
            return httpx.Response(200, json={"status": "ok"})
        raise httpx.ConnectError("[Errno -2] Name or service not known")

    h.http.routes["http://demo-target-"] = route


async def test_network_not_joined_offers_the_join_button(harness_factory, registry):
    docker = FakeDocker.for_profile(registry.get("demo-target"))  # type: ignore[arg-type]
    docker.add_self("autoops", ["autoops-net"])
    async for h in harness_factory(docker=docker, **READY):
        prepare(h)
        no_dns(h)
        body = await readiness(h)
        net = by_id(body)["network_reachable"]
        assert net["status"] == "fail" and net["action"] == "join_network"
        assert "demo-target-api" not in net["detail"] or "api" in net["detail"]
        assert by_id(body)["health_urls"]["status"] == "skipped"  # not blamed on the service
        assert body["ready"] is False
        # the button: join, then the checklist turns green
        assert (await h.client.post("/projects/demo-target/network/join")).status_code == 200
        body = await readiness(h)
        assert by_id(body)["network_reachable"]["status"] == "ok"
        assert by_id(body)["health_urls"]["status"] == "ok"


async def test_network_unreachable_outside_a_container(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        no_dns(h)
        net = by_id(await readiness(h))["network_reachable"]
        assert net["status"] == "fail" and net["action"] == "open_project"
        assert "not running in a container" in net["detail"]


async def test_health_url_answers_with_an_error(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        h.http.health[API_URL] = (500, "boom")
        c = by_id(await readiness(h))["health_urls"]
        assert c["status"] == "fail" and "500" in c["detail"] and c["action"] == "open_project"
        assert by_id(await readiness(h))["network_reachable"]["status"] == "ok"


async def test_no_health_urls_is_skipped(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        for svc in h.services.projects.registry.profiles["demo-target"].services.values():
            svc.health = None
        checks = by_id(await readiness(h))
        assert checks["health_urls"]["status"] == "skipped"
        assert checks["network_reachable"]["status"] == "skipped"


async def test_metrics_variants(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        h.prom.values.clear()  # Prometheus is up but scrapes nothing for this project
        c = by_id(await readiness(h))["metrics"]
        assert c["status"] == "skipped" and "demo-target" in c["detail"]
        h.prom.values['up{project="demo-target"}'] = 0
        assert by_id(await readiness(h))["metrics"]["status"] == "warn"
        h.prom.ready = False
        c = by_id(await readiness(h))["metrics"]
        assert c["status"] == "fail" and c["action"] == "open_settings"
        h.services.prometheus = None
        assert by_id(await readiness(h))["metrics"]["status"] == "skipped"


async def test_log_watch_states(harness_factory):
    async for h in harness_factory():  # detectors off in the test settings
        prepare(h)
        c = by_id(await readiness(h))["log_watch"]
        assert c["status"] == "warn" and "AUTOOPS_LOG_WATCH_ENABLED" in c["fix"]
    async for h in harness_factory(**READY):
        for name in list(h.docker.containers):
            h.docker.logs_by_name[name] = []
        c = by_id(await readiness(h))["log_watch"]
        assert c["status"] == "warn" and "stdout" in c["fix"]
        h.docker.logs_by_name["demo-target-api"] = ["hello"]
        assert by_id(await readiness(h))["log_watch"]["status"] == "ok"
        h.services.projects.registry.profiles["demo-target"].enabled = False
        assert by_id(await readiness(h))["log_watch"]["status"] == "warn"
        task = next(t for t in h.services.tasks if t.get_name() == "log-watcher")
        task.cancel()
        await wait_for(task.done)
        h.services.projects.registry.profiles["demo-target"].enabled = True
        assert by_id(await readiness(h))["log_watch"]["status"] == "fail"


async def test_repository_variants(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        github(h, repo=False)  # a private repo the token cannot see answers 404
        c = by_id(await readiness(h))["repository"]
        assert c["status"] == "fail" and "cannot see" in c["fix"] and c["action"] == "open_settings"
        assert by_id(await readiness(h))["source_mapping"]["status"] == "skipped"
        github(h, branch=False)
        c = by_id(await readiness(h))["repository"]
        assert c["status"] == "fail" and "does not exist" in c["fix"]
        assert c["action"] == "open_project"
        h.http.routes.pop(REPO_API)
        h.http.routes[REPO_API] = lambda r: httpx.Response(500, text="oops")
        assert by_id(await readiness(h))["repository"]["status"] == "fail"
    async for h in harness_factory(log_watch_enabled=False):  # no token anywhere
        c = by_id(await readiness(h))["repository"]
        assert c["status"] == "warn" and c["action"] == "open_settings"


async def test_source_mapping_variants(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        github(h, tree={"tree": [{"type": "blob", "path": "other/thing.go"}]})
        c = by_id(await readiness(h))["source_mapping"]
        assert c["status"] == "warn" and "/app/app.py" in c["detail"]
        # no stack trace: fall back to the container's WORKDIR
        h.docker.logs_by_name["demo-target-api"] = ["INFO ok"]
        c = by_id(await readiness(h))["source_mapping"]
        assert c["status"] == "skipped"
        h.docker.containers["demo-target-api"].workdir = "/app"
        github(h)
        h.docker.logs_by_name["demo-target-api"] = ["INFO ok"]
        c = by_id(await readiness(h))["source_mapping"]
        assert c["status"] == "ok" and "WORKDIR /app" in c["detail"]


async def test_policy_variants(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        profile = h.services.projects.registry.profiles["demo-target"]
        rules = list(profile.remediation)
        profile.remediation = []
        c = by_id(await readiness(h))["policy"]
        assert c["status"] == "fail" and c["action"] == "open_project"
        profile.remediation = [*rules, rules[0].model_copy(update={"targets": ["redis"]})]
        profile.remediation[-1].approval = "auto"  # type: ignore[assignment]
        c = by_id(await readiness(h))["policy"]
        assert c["status"] == "warn" and "restart_container on redis" in c["detail"]


async def test_llm_variants(harness_factory):
    async for h in harness_factory(**READY):
        prepare(h)
        assert by_id(await readiness(h))["llm"]["status"] == "ok"  # off: rule-based
        r = await h.client.put("/settings", json={"llm": {"mode": "openai"}})
        assert r.status_code == 200, r.text
        c = by_id(await readiness(h))["llm"]
        assert c["status"] == "fail" and c["action"] == "open_settings"
        await h.client.put("/settings", json={"llm": {"mode": "local"}})
        assert by_id(await readiness(h))["llm"]["status"] == "fail"
        await h.client.put(
            "/settings", json={"llm": {"mode": "local", "base_url": "http://llm.local/v1"}}
        )
        assert by_id(await readiness(h))["llm"]["status"] == "ok"
        await h.client.put("/settings", json={"llm": {"mode": "openai", "api_key": "sk-test"}})
        assert by_id(await readiness(h))["llm"]["status"] == "ok"


# ---- test incident ----


async def test_test_incident_plans_but_executes_nothing(harness_factory):
    async for h in harness_factory(mode="autonomous"):
        # a stopped API in autonomous mode would normally be started automatically
        h.docker.containers["demo-target-api"].state = "exited"
        h.docker.containers["demo-target-api"].exit_code = 1
        r = await h.client.post("/projects/demo-target/readiness/test-incident")
        assert r.status_code == 200, r.text
        inc = r.json()
        assert inc["labels"]["test"] == "true" and inc["severity"] == "info"
        assert inc["source"] == "manual" and inc["project"] == "demo-target"
        await wait_for(lambda: _planned(h, inc["id"]))
        await h.idle()
        d = await h.detail(inc["id"])
        assert {"triage", "logs", "rca", "planner", "policy"} <= {s["agent"] for s in d["steps"]}
        assert d["actions"], "the plan is still shown"
        assert all(
            a["status"] == "rejected" and a["result"] == "test incident" for a in d["actions"]
        )
        changing = ("start", "restart", "stop", "kill", "recreate", "scale")
        assert not [c for c in h.docker.calls if c[0] in changing]
        assert not [c for c in h.docker.calls if c[0] == "exec" and "FLUSH" in c[2]]
        assert "executor" not in [s["agent"] for s in d["steps"]]
        assert d["status"] == "escalated" and d["postmortem_id"] is None
        assert (await h.client.get("/postmortems")).json().__len__() == 2  # seeds only


async def _planned(h, incident_id):
    d = await h.detail(incident_id)
    return any(s["agent"] == "policy" for s in d["steps"])


async def test_test_incident_errors(harness):
    assert (await harness.client.post("/projects/nope/readiness/test-incident")).status_code == 404
    profile = harness.services.projects.registry.profiles["demo-target"]
    profile.enabled = False
    r = await harness.client.post("/projects/demo-target/readiness/test-incident")
    assert r.status_code == 409
