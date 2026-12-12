# ruff: noqa: B023
"""Detectors that need no metrics: log error bursts and health probes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from autoops.agents import heuristics as h
from autoops.alerts import Alert, AlertStatus, Severity
from autoops.profiles import ProfileRegistry
from autoops.tools.docker import ExpectedDisruptions
from autoops.tools.health import HealthProber
from autoops.watchers.health_prober import HealthProbeWatcher
from autoops.watchers.log_watcher import LogWatcher
from tests.conftest import PROJECTS, wait_for
from tests.fakes import FakeDocker, FakeHTTP

API = "demo-target-api"
API_URL = "http://demo-target-api:8000/health"
QDRANT_URL = "http://demo-target-qdrant:6333/readyz"


class Sink:
    """Collects what a detector hands to IncidentService.ingest_alerts."""

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    async def __call__(self, alerts: list[Alert], group_only: bool = False) -> None:
        self.alerts += alerts

    @property
    def firing(self) -> list[Alert]:
        return [a for a in self.alerts if a.status == AlertStatus.FIRING]

    @property
    def resolved(self) -> list[Alert]:
        return [a for a in self.alerts if a.status == AlertStatus.RESOLVED]


def log_watcher(registry, docker, sink, **kw) -> LogWatcher:
    kw.setdefault("threshold", 5)
    kw.setdefault("window", 60.0)
    return LogWatcher(
        docker, lambda: registry, sink, kw.pop("disruptions", ExpectedDisruptions()), **kw
    )


def errors(docker: FakeDocker, n: int, name: str = API, line: str = "ERROR boom {}") -> None:
    for i in range(n):
        docker.add_log(name, line.format(i))


# ---- log error bursts ----


async def test_burst_raises_one_alert(registry, harness):
    docker, sink = harness.docker, Sink()
    w = log_watcher(registry, docker, sink)
    errors(docker, 4)
    docker.add_log(API, "INFO all fine")
    await w.tick()
    assert sink.alerts == []  # below the threshold; INFO lines are not errors
    errors(docker, 3, line="ERROR connection reset {}")
    await w.tick()
    [alert] = sink.firing
    assert (alert.name, alert.source, alert.severity) == ("LogErrorBurst", "log_watch", "warning")
    assert (alert.project, alert.service) == ("demo-target", "api")
    assert alert.labels["container"] == API
    assert alert.labels["project"] == "demo-target" and alert.labels["service"] == "api"
    assert "ERROR" in alert.labels["sample"]
    await w.tick()
    assert len(sink.alerts) == 1  # still firing: not repeated


async def test_traceback_makes_it_critical(registry, harness):
    docker, sink = harness.docker, Sink()
    errors(docker, 5)
    docker.add_log(API, "Traceback (most recent call last):")
    await log_watcher(registry, docker, sink).tick()
    [alert] = sink.firing
    assert alert.severity == Severity.CRITICAL
    assert "Traceback" in alert.labels["sample"]


async def test_no_line_is_counted_twice(registry, harness):
    docker, sink = harness.docker, Sink()
    w = log_watcher(registry, docker, sink)
    errors(docker, 3)
    await w.tick()
    first_since = [s for n, s in docker.log_calls if n == API]
    await w.tick()  # Docker serves the same second again: the cursor must drop the old lines
    await w.tick()
    assert sink.alerts == []  # 3 lines read three times would have been 9 >= 5
    assert first_since[0] is not None
    assert all(s is not None for n, s in docker.log_calls if n == API)
    errors(docker, 2)
    await w.tick()
    assert len(sink.firing) == 1  # 3 + 2 distinct lines


async def test_untimestamped_logs_are_not_double_counted(registry, harness):
    docker, sink = harness.docker, Sink()
    docker.logs_by_name[API] = [f"ERROR plain {i}" for i in range(3)]
    w = log_watcher(registry, docker, sink)
    for _ in range(4):
        await w.tick()
    assert sink.alerts == []
    docker.logs_by_name[API] += ["ERROR plain 3", "ERROR plain 4"]
    await w.tick()
    assert len(sink.firing) == 1


async def test_resolves_when_quiet_for_a_window(registry, harness):
    docker, sink = harness.docker, Sink()
    w = log_watcher(registry, docker, sink, window=60.0)
    errors(docker, 6)
    await w.tick()
    assert len(sink.firing) == 1 and not sink.resolved
    w.window = 0.05
    await asyncio.sleep(0.1)  # the burst is now older than one window
    await w.tick()
    [resolved] = sink.resolved
    assert resolved.name == "LogErrorBurst" and resolved.fingerprint == sink.firing[0].fingerprint
    await w.tick()
    assert len(sink.resolved) == 1
    # a new burst fires again
    w.window = 60.0
    errors(docker, 5, line="ERROR second wave {}")
    await w.tick()
    assert len(sink.firing) == 2


async def test_old_lines_age_out_of_the_window(registry, harness):
    docker, sink = harness.docker, Sink()
    old = datetime.now(UTC) - timedelta(minutes=10)
    for i in range(10):
        docker.add_log(API, f"ERROR ancient {i}", at=old)
    w = log_watcher(registry, docker, sink)
    await w.tick()
    assert sink.alerts == []


async def test_own_remediation_restart_does_not_fire(registry, harness):
    docker, sink = harness.docker, Sink()
    disruptions = ExpectedDisruptions()
    w = log_watcher(registry, docker, sink, disruptions=disruptions)
    disruptions.mark(API)  # AutoOps is restarting the API
    errors(docker, 10, line="ERROR shutting down {}")
    await w.tick()
    assert sink.alerts == []
    disruptions._until[API] = 0  # the expected window is over
    await w.tick()
    assert sink.alerts == []  # the noise was swallowed, not deferred
    errors(docker, 5, line="ERROR real {}")
    await w.tick()
    assert len(sink.firing) == 1


async def test_skips_stopped_disabled_and_own_containers(registry, harness):
    docker, sink = harness.docker, Sink()
    errors(docker, 10)
    docker.containers[API].state = "exited"
    w = log_watcher(registry, docker, sink)
    await w.tick()
    assert sink.alerts == [] and API not in [n for n, _ in docker.log_calls]

    docker.containers[API].state = "running"
    docker.add_self("demo-target-web")  # pretend AutoOps itself is that container
    errors(docker, 10, name="demo-target-web")
    docker.log_calls.clear()
    await w.tick()
    assert "demo-target-web" not in [n for n, _ in docker.log_calls]

    seen = len(sink.alerts)  # the API (running again) did fire
    registry.profiles["demo-target"].enabled = False
    docker.log_calls.clear()
    await w.tick()
    assert docker.log_calls == [] and len(sink.alerts) == seen


async def test_reads_each_running_container_once_per_tick(registry, harness):
    docker, sink = harness.docker, Sink()
    w = log_watcher(registry, docker, sink)
    await w.tick()
    names = [n for n, _ in docker.log_calls]
    assert sorted(names) == sorted(set(names)) and len(names) == 5
    assert w.containers_scanned == 5


# ---- health probes ----


def prober(registry, docker, http: FakeHTTP, sink, **kw) -> HealthProbeWatcher:
    kw.setdefault("failures", 3)
    return HealthProbeWatcher(
        docker,
        lambda: registry,
        sink,
        HealthProber(http.client()),
        kw.pop("disruptions", ExpectedDisruptions()),
        **kw,
    )


async def test_probe_failures_then_recovery(registry, harness):
    http, sink = FakeHTTP(), Sink()
    http.health[API_URL] = (503, "down")
    w = prober(registry, harness.docker, http, sink)
    await w.tick()
    await w.tick()
    assert sink.alerts == []
    await w.tick()
    [alert] = sink.firing
    assert (alert.name, alert.source, alert.severity) == (
        "HealthProbeFailing",
        "health_probe",
        "critical",
    )
    assert alert.labels["url"] == API_URL and "503" in alert.labels["error"]
    assert (alert.project, alert.service) == ("demo-target", "api")
    await w.tick()
    assert len(sink.firing) == 1  # not repeated
    http.health[API_URL] = (200, "ok")
    await w.tick()
    [resolved] = sink.resolved  # the first success resolves
    assert resolved.fingerprint == alert.fingerprint


async def test_a_success_resets_the_failure_count(registry, harness):
    http, sink = FakeHTTP(), Sink()
    w = prober(registry, harness.docker, http, sink)
    for code in (500, 500, 200, 500, 500):
        http.health[API_URL] = (code, "")
        await w.tick()
    assert sink.alerts == []


async def test_connection_refused_counts_as_failure(registry, harness):
    http, sink = FakeHTTP(), Sink()

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 111] Connection refused")

    http.routes[API_URL] = refuse
    w = prober(registry, harness.docker, http, sink, failures=2)
    await w.tick()
    await w.tick()
    assert len(sink.firing) == 1 and "refused" in sink.firing[0].labels["error"].lower()


async def test_unresolvable_host_is_a_network_problem_not_an_outage(registry, harness):
    http, sink = FakeHTTP(), Sink()

    def no_dns(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno -2] Name or service not known")

    http.routes["http://demo-target-"] = no_dns
    w = prober(registry, harness.docker, http, sink, failures=1)
    for _ in range(3):
        await w.tick()
    assert sink.alerts == []


async def test_probe_skips_stopped_expected_disabled_and_starting(registry, harness):
    docker, http, sink = harness.docker, FakeHTTP(), Sink()
    http.health[API_URL] = (500, "")
    http.health[QDRANT_URL] = (200, "ok")
    disruptions = ExpectedDisruptions()
    w = prober(registry, docker, http, sink, failures=1, disruptions=disruptions)

    docker.containers[API].state = "exited"  # the events watcher owns stopped containers
    await w.tick()
    assert sink.alerts == []
    assert API_URL not in [str(r.url) for r in http.requests]

    docker.containers[API].state = "running"
    disruptions.mark(API)
    await w.tick()
    assert sink.alerts == []

    disruptions._until[API] = 0
    docker.containers[API].health = "starting"
    await w.tick()
    assert sink.alerts == []

    docker.containers[API].health = "none"
    registry.profiles["demo-target"].enabled = False
    await w.tick()
    assert sink.alerts == []
    registry.profiles["demo-target"].enabled = True
    await w.tick()
    assert len(sink.firing) == 1


# ---- through the real ingest path: the agent graph investigates them ----


async def test_log_burst_becomes_an_investigated_incident(harness_factory):
    async for h_ in harness_factory(
        log_watch_enabled=True,
        log_watch_interval_seconds=0.05,
        log_error_burst_threshold=3,
        log_error_burst_window_seconds=0.6,
    ):
        errors(h_.docker, 4, name="demo-target-api", line="ERROR cannot reach payment {}")
        incident = await wait_for(lambda: _first_incident(h_))
        d = await h_.detail(incident["id"])
        assert d["source"] == "log_watch" and d["alert_name"] == "LogErrorBurst"
        assert (d["project"], d["service"]) == ("demo-target", "api")
        d = await _investigated(h_, incident["id"])
        assert {"triage", "logs", "rca", "planner"} <= {s["agent"] for s in d["steps"]}
        assert d["status"] == "awaiting_approval"
        assert d["alert_count"] == 1  # grouped, not re-opened, while the burst continues
        # quiet for one window: resolved at the source
        d = await wait_for(lambda: _resolved(h_, incident["id"]), timeout=10)
        assert d["status"] == "resolved" and d["resolved_by"] == "source"


async def _investigated(h_, incident_id):
    """Wait until the agent graph has produced a root cause and is idle again."""
    await wait_for(lambda: _with_rca(h_, incident_id))
    await h_.idle()
    return await h_.detail(incident_id)


async def _with_rca(h_, incident_id):
    return (await h_.detail(incident_id))["rca"]


async def _first_incident(h_):
    rows = (await h_.client.get("/incidents")).json()
    return rows[0] if rows else None


async def _resolved(h_, incident_id):
    d = await h_.detail(incident_id)
    return d if d["status"] == "resolved" else None


async def test_traceback_burst_is_a_critical_code_bug(harness_factory):
    async for h_ in harness_factory(
        log_watch_enabled=True,
        log_watch_interval_seconds=0.05,
        log_error_burst_threshold=2,
        log_error_burst_window_seconds=30,
    ):
        h_.docker.add_log("demo-target-api", "Traceback (most recent call last):")
        errors(h_.docker, 3, name="demo-target-api", line='  File "/app/app.py", line 9, in f {}')
        h_.docker.add_log("demo-target-api", "ZeroDivisionError: division by zero")
        incident = await wait_for(lambda: _first_incident(h_))
        d = await _investigated(h_, incident["id"])
        assert d["severity"] == "critical" and d["source"] == "log_watch"
        assert d["rca"]["category"] == "code_bug"


async def test_probe_failure_becomes_an_investigated_incident(harness_factory):
    async for h_ in harness_factory(
        health_probe_enabled=True, health_probe_interval_seconds=0.05, health_probe_failures=2
    ):
        h_.http.health[API_URL] = (500, "boom")
        incident = await wait_for(lambda: _first_incident(h_))
        d = await _investigated(h_, incident["id"])
        assert d["source"] == "health_probe" and d["alert_name"] == "HealthProbeFailing"
        assert d["severity"] == "critical" and d["labels"]["url"] == API_URL
        assert d["rca"]["category"] == "crash"
        assert d["actions"] and d["actions"][0]["action"] == "restart_container"
        h_.http.health[API_URL] = (200, "ok")  # recovers on its own
        d = await wait_for(lambda: _resolved(h_, incident["id"]), timeout=10)
        assert d["resolved_by"] == "source"


# ---- offline heuristics for the new alert names ----


def rca(alert, signals=(), state=None, service="api", registry: ProfileRegistry | None = None):
    profile = (registry or ProfileRegistry.load_dir(PROJECTS)).get("demo-target")
    return h.offline_rca(
        alert_name=alert,
        service=service,
        profile=profile,
        logs={"signals": list(signals)},
        metrics={},
        changes={"containers": {service: state or {"state": "running"}}},
        knowledge={},
    )


def sig(sig_id, category, service="api"):
    return {
        "id": sig_id,
        "service": service,
        "seen_in": "api",
        "category": category,
        "description": sig_id,
        "line": "x",
        "count": 3,
    }


def test_log_error_burst_rules():
    assert rca("LogErrorBurst", [sig("traceback", "code_bug")])["category"] == "code_bug"
    assert rca("LogErrorBurst")["category"] == "unknown"
    dep = rca("LogErrorBurst", [sig("redis_unreachable", "dependency_down", "redis")])
    assert dep["category"] == "dependency_down" and dep["affected_services"] == ["redis"]


def test_health_probe_failing_rules():
    down = rca("HealthProbeFailing", state={"state": "exited", "exit_code": 1})
    assert down["category"] == "crash"
    dep = rca("HealthProbeFailing", [sig("pg_unreachable", "dependency_down", "postgres")])
    assert dep["category"] == "dependency_down"
    assert rca("HealthProbeFailing")["category"] == "crash"
    assert h.is_error_line("ERROR x") and not h.is_error_line("INFO ok")
    assert h.is_critical_line("panic: nil pointer") and not h.is_critical_line("ERROR x")
