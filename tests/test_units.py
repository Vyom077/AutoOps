"""Unit tests: heuristics, policy, executor, Prometheus/Docker/GitHub tools, code-fix helpers."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from autoops.agents import heuristics as h
from autoops.agents.codefix import map_to_repo, traceback_files
from autoops.config import Mode
from autoops.profiles import Approval, ProfileRegistry
from autoops.remediation.executor import Executor, describe
from autoops.remediation.policy import decide, effective_approval
from autoops.settings_store import RuntimeSettings
from autoops.tools.docker import (
    ExpectedDisruptions,
    ImageInfo,
    _parse_time,
    compute_stats,
    container_info_from_attrs,
)
from autoops.tools.github import GitHubClient, parse_repo
from autoops.tools.prometheus import PrometheusError, recovery_check, standard_queries
from tests.fakes import FakeDocker, FakePrometheus

# ---------------- heuristics ----------------


@pytest.fixture
def demo(registry: ProfileRegistry):
    return registry.get("demo-target")


def test_scan_logs_signatures(demo):
    lines = [
        "ERROR Error 111 connecting to redis:6379. Connection refused.",
        "asyncpg.exceptions.TooManyConnectionsError: sorry, too many clients already",
        "Traceback (most recent call last):",
        '172.18.0.2 - "GET /products HTTP/1.1" 500',
    ]
    signals, errors, http5 = h.scan_logs(lines, "api", demo)
    ids = {(s["id"], s["service"]) for s in signals}
    assert ("redis_unreachable", "redis") in ids
    assert ("pg_too_many", "postgres") in ids
    assert ("traceback", "api") in ids
    assert errors >= 3 and http5 == 1


def test_health_signals(demo):
    body = '{"detail": {"postgres": "ok", "redis": "error: ConnectionError"}}'
    [sig] = h.health_signals(body, demo, "api")
    assert (sig["id"], sig["service"], sig["category"]) == (
        "redis_unreachable",
        "redis",
        "dependency_down",
    )


def test_cluster_errors():
    lines = [f"2026-01-01T00:00:0{i}Z ERROR timeout after {i}ms" for i in range(5)] + ["ok"]
    [(example, count)] = h.cluster_errors(lines)
    assert count == 5 and "ERROR timeout" in example


def rca(alert, service, demo, **kw):
    args = {"logs": {}, "metrics": {}, "changes": {}, "knowledge": {}} | kw
    return h.offline_rca(alert_name=alert, service=service, profile=demo, **args)


@pytest.mark.parametrize(
    "alert,service,changes,category,affected",
    [
        (
            "RedisDown",
            "redis",
            {"containers": {"redis": {"state": "exited"}}},
            "dependency_down",
            ["redis"],
        ),
        ("PostgresDown", "postgres", {}, "dependency_down", ["postgres"]),
        ("RedisMemoryHigh", "redis", {}, "resource_exhaustion", ["redis"]),
        ("PostgresConnectionsHigh", "postgres", {}, "resource_exhaustion", ["postgres"]),
        ("ServiceDown", "api", {}, "crash", ["api"]),
        (
            "ContainerDied",
            "api",
            {"containers": {"api": {"state": "exited", "exit_code": 137}}},
            "crash",
            ["api"],
        ),
        (
            "ContainerOOMKilled",
            "api",
            {"containers": {"api": {"oom_killed": True}}},
            "resource_exhaustion",
            ["api"],
        ),
        ("Weird", "api", {"image_changed": True, "previous_image": "api:1"}, "bad_deploy", ["api"]),
        ("Weird", "api", {}, "unknown", ["api"]),
    ],
)
def test_offline_rca(demo, alert, service, changes, category, affected):
    out = rca(alert, service, demo, changes=changes)
    assert out["category"] == category
    assert out["affected_services"] == affected
    assert 0 < out["confidence"] <= 1


def test_offline_rca_uses_log_signals(demo):
    logs = {
        "signals": h.scan_logs(
            ["OOM command not allowed when used memory > 'maxmemory'"], "api", demo
        )[0]
    }
    redis_hot = {
        "anomalies": [{"name": "redis: redis usage ratio", "value": 1.1, "service": "redis"}]
    }
    out = rca("HighErrorRate", "api", demo, logs=logs, metrics=redis_hot)
    assert (out["category"], out["affected_services"]) == ("resource_exhaustion", ["redis"])
    # a log line alone (no live redis anomaly) is not enough to blame redis
    out = rca("HighErrorRate", "api", demo, logs=logs)
    assert out["affected_services"] != ["redis"]
    logs = {"signals": h.health_signals('{"redis": "error: x"}', demo, "api")}
    out = rca(
        "HighErrorRate",
        "api",
        demo,
        logs=logs,
        changes={"containers": {"redis": {"state": "exited"}}},
    )
    assert (out["category"], out["affected_services"]) == ("dependency_down", ["redis"])
    assert out["confidence"] >= 0.85


def plan(demo, rca_out, service, changes=None):
    return h.allowlisted(
        h.candidate_actions(rca=rca_out, service=service, profile=demo, changes=changes or {}), demo
    )


def test_offline_plans(demo):
    p = plan(demo, {"category": "resource_exhaustion", "affected_services": ["redis"]}, "redis")
    assert [(a["action"], a["target"]) for a in p] == [
        ("flush_redis_keys", "redis"),
        ("restart_container", "redis"),
    ]
    p = plan(
        demo, {"category": "resource_exhaustion", "affected_services": ["postgres"]}, "postgres"
    )
    assert p[0]["action"] == "kill_idle_pg_connections" and p[0]["params"] == {"idle_seconds": 60}
    # stopped dependency -> start first, restart as the fallback
    p = plan(
        demo,
        {"category": "dependency_down", "affected_services": ["redis"]},
        "api",
        {"containers": {"redis": {"state": "exited"}}},
    )
    assert [a["action"] for a in p] == ["start_container", "restart_container"]
    p = plan(
        demo,
        {"category": "bad_deploy", "affected_services": ["api"]},
        "api",
        {"previous_image": "demo-target-api:v1"},
    )
    assert p[0] == {
        "action": "rollback_image",
        "target": "api",
        "params": {"image": "demo-target-api:v1"},
        "reason": "Roll back to the previous image demo-target-api:v1.",
    }
    assert plan(demo, {"category": "crash", "affected_services": []}, None) == []


# ---------------- policy ----------------


def test_policy(demo):
    s = RuntimeSettings(mode=Mode.AUTONOMOUS)
    auto = decide(
        profile=demo, action="restart_container", target="api", settings=s, auto_actions_last_hour=0
    )
    assert auto.auto
    human = decide(
        profile=demo,
        action="flush_redis_keys",
        target="redis",
        settings=s,
        auto_actions_last_hour=0,
    )
    assert not human.auto and "human" in human.reason
    assert effective_approval(demo, "rollback_image", "api") == Approval.HUMAN  # high risk
    limited = decide(
        profile=demo,
        action="restart_container",
        target="api",
        settings=s,
        auto_actions_last_hour=10,
    )
    assert not limited.auto
    approval_mode = RuntimeSettings(mode=Mode.APPROVAL)
    assert not decide(
        profile=demo,
        action="restart_container",
        target="api",
        settings=approval_mode,
        auto_actions_last_hour=0,
    ).auto
    with pytest.raises(ValueError):
        effective_approval(demo, "stop_container", "api")


# ---------------- executor ----------------


async def test_executor_actions(demo):
    docker = FakeDocker.for_profile(demo)
    docker.containers["demo-target-postgres"].env = {"POSTGRES_USER": "shop", "POSTGRES_DB": "shop"}
    calls = []

    def handler(name, cmd):
        calls.append(cmd)
        if "psql" in json.dumps(cmd):
            return 0, "4\n"
        if "DBSIZE" in json.dumps(cmd):
            return 0, "10\n"
        return 0, "OK\n"

    docker.exec_handler = handler
    ex = Executor(docker, ExpectedDisruptions())
    r = await ex.execute("kill_idle_pg_connections", "postgres", {"idle_seconds": 30}, demo)
    assert r.ok and "terminated 4" in r.message
    assert calls[-1][:5] == ["psql", "-U", "shop", "-d", "shop"]
    assert "interval '30 seconds'" in calls[-1][-1]

    r = await ex.execute("flush_redis_keys", "redis", {"pattern": "cache:*"}, demo)
    assert r.ok
    assert any(c[0] == "sh" and "--pattern 'cache:*'" in c[2] for c in calls)

    r = await ex.execute("rollback_image", "api", {"image": "api:v1"}, demo)
    assert r.ok and r.rollback == {"image": "api:latest"}
    assert docker.containers["demo-target-api"].image == "api:v1"
    rb = await ex.rollback("rollback_image", "api", r.rollback, demo)
    assert rb.ok and docker.containers["demo-target-api"].image == "api:latest"

    r = await ex.execute("scale_service", "api", {"replicas": 3}, demo)
    assert r.ok and "3 replica" in r.message
    assert (await ex.execute("stop_container", "web", {}, demo)).ok
    assert docker.containers["demo-target-web"].state == "exited"
    assert (await ex.execute("noop_escalate", "api", {"message": "hi"}, demo)).ok
    assert not (await ex.execute("restart_container", "nope", {}, demo)).ok
    assert not (await ex.execute("open_pull_request", "api", {}, demo)).ok  # no token

    docker.exec_handler = lambda *_: (1, "ERR boom")
    assert not (await ex.execute("flush_redis_keys", "redis", {}, demo)).ok
    assert not (
        await Executor(None, ExpectedDisruptions()).execute("start_container", "api", {}, demo)
    ).ok


def test_describe(demo):
    assert describe("restart_container", "api", {}, demo).startswith(
        "docker restart demo-target-api"
    )
    assert "idle > 60 s" in describe("kill_idle_pg_connections", "postgres", {}, demo)


async def test_open_pull_request_via_github(demo):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if "/git/ref/heads/" in path:
            return httpx.Response(404)
        if request.method == "GET" and "/contents/" in path:
            return httpx.Response(200, json={"content": "eA==", "sha": "s1"})
        if path.endswith("/pulls"):
            return httpx.Response(
                201, json={"number": 7, "html_url": "https://github.com/x/y/pull/7"}
            )
        return httpx.Response(201, json={})

    gh = GitHubClient("tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    ex = Executor(FakeDocker(), ExpectedDisruptions(), lambda _p: gh)
    r = await ex.execute(
        "open_pull_request",
        "api",
        {
            "title": "fix",
            "body": "b",
            "branch": "autoops/fix",
            "files": [{"path": "a.py", "content": "y"}],
        },
        demo,
    )
    assert r.ok and "#7" in r.message
    assert ("POST", "/repos/datascience-spec/autoops-vyom/git/refs") in seen
    assert ("PUT", "/repos/datascience-spec/autoops-vyom/contents/a.py") in seen


def test_parse_repo():
    assert parse_repo("https://github.com/a/b.git") == ("a", "b")
    assert parse_repo("git@github.com:a/b") == ("a", "b")


def test_codefix_helpers():
    lines = [
        '  File "/app/app.py", line 12, in get',
        '  File "/usr/lib/python3/site-packages/x.py", line 1',
    ]
    assert traceback_files(lines) == ["/app/app.py"]
    assert map_to_repo("/app/app.py", ["README.md", "demo-target/api/app.py", "app.py.bak"]) == (
        "demo-target/api/app.py"
    )


# ---------------- tools ----------------


async def test_prometheus_tool():
    fake = FakePrometheus()
    fake.values["redis_up"] = 0
    tool = fake.tool()
    assert await tool.ready()
    assert await tool.query_value("max(redis_up{})") == 0
    assert await tool.query_value("missing") is None
    series = await tool.query_range("redis_up", datetime.now(UTC) - timedelta(minutes=5))
    assert len(series[0].points) == 5 and series[0].sparkline()[0]["v"] == 0
    fake.firing.add("RedisDown")
    assert await tool.firing_alerts("RedisDown", "demo-target", "redis") == 1

    def bad(_request):
        return httpx.Response(400, json={"status": "error", "error": "parse error"})

    from autoops.tools.prometheus import PrometheusTool

    broken = PrometheusTool("http://p", httpx.AsyncClient(transport=httpx.MockTransport(bad)))
    with pytest.raises(PrometheusError, match="parse error"):
        await broken.query("up{")


def test_standard_queries():
    names = [q.name for q in standard_queries("redis", "p", "redis", "c")]
    assert "redis memory used / maxmemory" in names
    pg = standard_queries("postgres", "p", "postgres", "c")
    assert any('project="p", service="postgres"' in q.promql for q in pg)
    assert recovery_check("RedisMemoryHigh", "p", "redis")[1] == 0.9
    assert recovery_check("Nope", "p", "s") is None


def test_docker_parsing():
    attrs = {
        "Id": "abc",
        "Name": "/demo-target-api",
        "RestartCount": 2,
        "Image": "sha256:1",
        "Created": "2026-11-02T03:00:00.123456789Z",
        "State": {
            "Status": "running",
            "Health": {"Status": "unhealthy"},
            "StartedAt": "2026-11-02T03:36:54.304626502Z",
            "FinishedAt": "0001-01-01T00:00:00Z",
            "ExitCode": 0,
            "OOMKilled": False,
        },
        "Config": {"Image": "api:latest", "Env": ["A=1", "B=x=y"], "Labels": {"k": "v"}},
    }
    info = container_info_from_attrs(attrs)
    assert (info.name, info.state, info.health, info.restart_count) == (
        "demo-target-api", "running", "unhealthy", 2,
    )  # fmt: skip
    assert info.env == {"A": "1", "B": "x=y"}
    assert info.started_at == datetime(2026, 11, 2, 3, 36, 54, 304626, tzinfo=UTC)
    assert info.finished_at is None and info.created_at is not None
    assert _parse_time("garbage") is None
    stats = compute_stats(
        {
            "cpu_stats": {
                "cpu_usage": {"total_usage": 200},
                "system_cpu_usage": 1000,
                "online_cpus": 2,
            },
            "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 500},
            "memory_stats": {"usage": 1000, "limit": 4000, "stats": {"inactive_file": 200}},
        }
    )
    assert (stats.cpu_percent, stats.memory_bytes, stats.memory_limit_bytes) == (40.0, 800, 4000)
    assert compute_stats({}).cpu_percent is None


def test_expected_disruptions():
    d = ExpectedDisruptions()
    d.mark("/x", 60)
    assert d.is_expected("x") and not d.is_expected("y")
    d.mark("z", -1)
    assert not d.is_expected("z")


async def test_changes_agent_detects_bad_deploy(harness):
    h = harness
    api = h.docker.containers["demo-target-api"]
    api.image = "demo-target-api:v2"
    api.image_id = "sha-v2"
    api.created_at = datetime.now(UTC) - timedelta(minutes=2)
    h.docker.image_list["demo-target-api"] = [
        ImageInfo("demo-target-api:v2", "sha-v2", datetime.now(UTC) - timedelta(minutes=3)),
        ImageInfo("demo-target-api:v1", "sha-v1", datetime.now(UTC) - timedelta(days=1)),
    ]
    h.docker.logs_by_name["demo-target-api"] = ["Traceback (most recent call last):"] * 3
    # what `docker compose up --build` leaves behind: the old container destroyed, a new one created
    h.docker.event_list = [
        {"Action": "destroy", "Actor": {"Attributes": {"name": "demo-target-api"}}, "time": 1},
        {"Action": "create", "Actor": {"Attributes": {"name": "demo-target-api"}}, "time": 2},
    ]
    r = await h.client.post(
        "/webhooks/generic",
        json={
            "name": "HighErrorRate",
            "project": "demo-target",
            "service": "api",
            "severity": "critical",
        },
    )
    await h.idle()
    d = await h.detail(r.json()["results"][0]["incident_id"])
    assert d["rca"]["category"] == "bad_deploy"
    first = d["actions"][0]
    assert (first["action"], first["params"], first["approval"]) == (
        "rollback_image", {"image": "demo-target-api:v1"}, "human",
    )  # fmt: skip


async def test_first_start_next_to_an_unrelated_older_image_is_not_a_bad_deploy(harness):
    """Regression (found installing on a fresh project): a container created minutes ago from
    python:3.14 while python:3.12 sits on the machine is not a deploy. No container was replaced,
    so a stack trace in the logs means a code bug."""
    h = harness
    api = h.docker.containers["demo-target-api"]
    api.image = "python:3.14-slim"
    api.image_id = "sha-new"
    api.created_at = datetime.now(UTC) - timedelta(minutes=2)
    h.docker.image_list["python"] = [
        ImageInfo("python:3.14-slim", "sha-new", datetime.now(UTC) - timedelta(minutes=3)),
        ImageInfo("python:3.12-slim", "sha-old", datetime.now(UTC) - timedelta(days=30)),
    ]
    h.docker.logs_by_name["demo-target-api"] = ["Traceback (most recent call last):"] * 3
    h.docker.event_list = [  # only the first creation, nothing was destroyed
        {"Action": "create", "Actor": {"Attributes": {"name": "demo-target-api"}}, "time": 1},
        {"Action": "start", "Actor": {"Attributes": {"name": "demo-target-api"}}, "time": 2},
    ]
    r = await h.client.post(
        "/webhooks/generic",
        json={
            "name": "HighErrorRate",
            "project": "demo-target",
            "service": "api",
            "severity": "critical",
        },
    )
    await h.idle()
    d = await h.detail(r.json()["results"][0]["incident_id"])
    assert d["rca"]["category"] == "code_bug"
    assert "previous image" not in next(s for s in d["steps"] if s["agent"] == "changes")["summary"]


def test_datastore_helpers():
    from autoops.tools.datastores import key_prefix, parse_info, suggest_idle_seconds

    assert key_prefix("session:bulk:12") == "session:bulk:"
    assert key_prefix("session:bulk:tail:1") == "session:bulk:"
    assert key_prefix("views:3") == "views:"
    assert parse_info("# Memory\r\nused_memory:100\r\nmaxmemory:200\r\n")["maxmemory"] == "200"
    assert suggest_idle_seconds([]) == 60
    groups = [
        {"state": "idle", "count": 25, "min_age_seconds": 22, "max_age_seconds": 40},
        {"state": "idle", "count": 2, "min_age_seconds": 1, "max_age_seconds": 3},
    ]
    assert suggest_idle_seconds(groups) == 20


async def test_plans_use_datastore_inspection(harness):
    """redis-oom / pg-conn-exhaust: params come from inspecting the datastores."""
    h = harness
    keys = "\n".join([f"session:bulk:{i}" for i in range(60)] + ["products:all", "views:1"])
    pg_rows = "idle|shop-export|24|25|31\nactive|psql|1|0|0\nidle||2|1|2\n"

    def handler(name, cmd):
        text = json.dumps(cmd)
        if "INFO" in text:
            return (
                0,
                "used_memory:67000000\r\nmaxmemory:67108864\r\nmaxmemory_policy:noeviction\r\n",
            )
        if "--scan --count" in text:
            return 0, keys
        if "pg_stat_activity" in text:
            return 0, pg_rows
        if "max_connections" in text:
            return 0, "30\n"
        return 0, "OK\n"

    h.docker.exec_handler = handler
    h.services.prometheus = None
    h.services.ctx.prometheus = None  # datastore inspection works without Prometheus
    for alert, service in (("RedisMemoryHigh", "redis"), ("PostgresConnectionsHigh", "postgres")):
        r = await h.client.post(
            "/webhooks/generic",
            json={"name": alert, "project": "demo-target", "service": service},
        )
        await h.idle()
        d = await h.detail(r.json()["results"][0]["incident_id"])
        first = d["actions"][0]
        metrics = next(s for s in d["steps"] if s["agent"] == "metrics")
        assert "abnormal" in metrics["summary"]
        if service == "redis":
            assert (first["action"], first["params"]) == (
                "flush_redis_keys",
                {"pattern": "session:bulk:*"},
            )
        else:
            assert (first["action"], first["params"]) == (
                "kill_idle_pg_connections",
                {"idle_seconds": 23},
            )


def test_offline_rca_prefers_own_container_state_over_stale_logs(demo):
    """Regression (found in live e2e): api killed while its logs still held Redis OOM lines
    from an earlier, already-fixed incident. The crash must win, not a Redis flush."""
    stale = {
        "signals": h.scan_logs(
            [
                "redis.exceptions.ResponseError: OOM command not allowed "
                "when used memory > 'maxmemory'"
            ],
            "api",
            demo,
        )[0]
    }
    changes = {"containers": {"api": {"state": "exited", "exit_code": 137}}}
    for alert in ("ContainerDied", "ServiceDown"):
        out = rca(alert, "api", demo, logs=stale, changes=changes)
        assert (out["category"], out["affected_services"]) == ("crash", ["api"])
        assert "137" in out["explanation"]
        p = plan(demo, out, "api", changes)
        assert p and p[0]["action"] == "start_container" and p[0]["target"] == "api"


def test_corrupted_cache_entry_is_flushed_narrowly(demo):
    """Regression (found in live e2e, api-error-storm): JSON decode errors on a cached value
    are a corrupted cache entry, not a code bug; flush only the named key prefix."""
    lines = [
        "Traceback (most recent call last):",
        '  File "/app/app.py", line 161, in list_products',
        "    products = json.loads(cached)",
        "json.decoder.JSONDecodeError: Unterminated string starting at: line 1 column 32",
    ]
    logs = {"signals": h.scan_logs(lines, "api", demo)[0]}
    out = rca("HighErrorRate", "api", demo, logs=logs)
    assert (out["category"], out["affected_services"]) == ("data_corruption", ["redis"])
    snap = {
        "redis": {
            "top_prefixes": [{"prefix": "views:", "keys": 9}, {"prefix": "products:", "keys": 1}]
        }
    }
    actions = h.allowlisted(
        h.candidate_actions(
            rca=out,
            service="api",
            profile=demo,
            changes={},
            datastores=snap,
            logs_signals=logs["signals"],
        ),
        demo,
    )
    assert [(a["action"], a["params"]["pattern"]) for a in actions] == [
        ("flush_redis_keys", "products:*"),
        ("flush_redis_keys", "*"),
    ]


def test_plain_json_error_in_request_is_not_cache_corruption(demo):
    lines = ["body = json.loads(request_body)", "json.decoder.JSONDecodeError: Expecting value"]
    ids = {s["id"] for s in h.scan_logs(lines, "api", demo)[0]}
    assert "cache_corrupt" not in ids


def test_oom_kill_alert_is_definitive(demo):
    out = rca(
        "ContainerOOMKilled", "api", demo, changes={"containers": {"api": {"state": "running"}}}
    )
    assert (out["category"], out["confidence"]) == ("resource_exhaustion", 0.9)


def test_code_bug_and_slow_path_get_no_runtime_action(demo):
    """Regression (found in live e2e, code-bug / api-latency): a restart cannot fix code and
    was falsely credited when the triggering traffic stopped."""
    tb = {"signals": h.scan_logs(["Traceback (most recent call last):"], "api", demo)[0]}
    hot = {"hot_paths": {"errors_per_s": [{"path": "/carts/{cart_id}/summary", "value": 5.9}]}}
    out = rca("HighErrorRate", "api", demo, logs=tb, metrics=hot)
    assert out["category"] == "code_bug" and "/carts/{cart_id}/summary" in out["explanation"]
    assert plan(demo, out, "api") == []

    slow = {
        "anomalies": [{"name": "api: p95 latency (s)", "value": 1.6, "service": "api"}],
        "hot_paths": {"p95_latency_s": [{"path": "/reports/sales", "value": 1.6}]},
    }
    out = rca("HighLatency", "api", demo, metrics=slow)
    assert out["category"] == "code_bug" and "/reports/sales" in out["explanation"]
    assert "slow code path" in out["root_cause"]
    assert plan(demo, out, "api") == []


def test_placeholder_secrets_from_env_example_are_ignored(monkeypatch):
    """`cp .env.example .env` must leave AutoOps offline, not 'configured' with a fake key."""
    from autoops.config import Settings

    for fake in ("sk-...", "sk-your-key-here", "  sk-...  "):
        assert Settings(_env_file=None, openai_api_key=fake).openai_api_key == ""
    assert Settings(_env_file=None, openai_api_key="sk-real123").openai_api_key == "sk-real123"
    assert Settings(_env_file=None, github_token="ghp_...").github_token == ""
