"""MySQL / MariaDB and MongoDB: health snapshots, safe fixes, alert rules, wizard defaults.

The commands run inside the database container (`docker exec`), so they are tested with the
fake Docker's exec handler; the real commands were also run against MySQL 8.4, MariaDB 11 and
MongoDB 8 containers."""

from __future__ import annotations

import json

import pytest

from autoops.agents.heuristics import (
    allowlisted,
    candidate_actions,
    health_signals,
    offline_rca,
)
from autoops.profiles import ProjectProfile
from autoops.remediation.catalog import CATALOG, get_spec
from autoops.remediation.executor import Executor, describe
from autoops.tools.datastores import (
    mongo_cmd,
    mongo_snapshot,
    mysql_cmd,
    mysql_snapshot,
    parse_mysql_groups,
)
from autoops.tools.docker import ExpectedDisruptions
from tests.fakes import FakeDocker

PROFILE = ProjectProfile.model_validate(
    {
        "project": "shop",
        "services": {
            "api": {"container": "shop-api", "type": "app"},
            "db": {"container": "shop-db", "type": "mysql"},
            "docs": {"container": "shop-docs", "type": "mongo"},
        },
        "remediation": [
            {"action": "kill_idle_mysql_connections", "targets": ["db"], "approval": "auto"},
            {"action": "kill_slow_mongo_operations", "targets": ["docs"], "approval": "human"},
            {"action": "restart_container", "targets": ["db", "docs"], "approval": "human"},
        ],
    }
)


def fake(handler) -> FakeDocker:
    d = FakeDocker.for_profile(PROFILE)
    d.exec_handler = handler
    return d


def sql_of(cmd) -> str:
    assert cmd[:2] == ["sh", "-c"] and cmd[3] == "sh"
    return cmd[4]


# ---- MySQL ----


def test_mysql_command_never_splices_sql_into_the_script_or_carries_a_password():
    cmd = mysql_cmd("SELECT 1; DROP DATABASE x")
    assert cmd[4] == "SELECT 1; DROP DATABASE x" and "DROP" not in cmd[2]
    assert "rootpw" not in " ".join(cmd)  # credentials come from the container's environment
    assert "MYSQL_ROOT_PASSWORD" in cmd[2] and "MARIADB_ROOT_PASSWORD" in cmd[2]


def test_parse_mysql_groups():
    text = "Sleep\t5\t12\t40\nQuery\t1\t31\t31\nbad line\nDaemon\tx\t0\t0\n"
    assert parse_mysql_groups(text) == [
        {"state": "idle", "count": 5, "min_age_seconds": 12, "max_age_seconds": 40},
        {"state": "query", "count": 1, "min_age_seconds": 31, "max_age_seconds": 31},
    ]


async def test_mysql_snapshot_reports_usage_and_a_threshold():
    def handler(_name, cmd):
        sql = sql_of(cmd)
        if "@@max_connections" in sql:
            return 0, "20\n"
        return 0, "Sleep\t17\t30\t90\nQuery\t1\t45\t45\n"

    snap = await mysql_snapshot(fake(handler), "shop-db")
    assert snap["connections"] == 18 and snap["max_connections"] == 20 and snap["ratio"] == 0.9
    assert snap["idle_connections"] == 17 and snap["slow_statements"] == 1
    assert snap["suggested_idle_seconds"] == 28  # catches the bulk of idle sessions


async def test_mysql_snapshot_error_is_reported_not_raised():
    snap = await mysql_snapshot(fake(lambda *_: (1, "ERROR 1045 Access denied\n")), "shop-db")
    assert "Access denied" in snap["error"]


async def test_kill_idle_mysql_connections_kills_only_what_the_select_returned():
    seen: list[str] = []

    def handler(_name, cmd):
        sql = sql_of(cmd)
        seen.append(sql)
        if sql.startswith("SELECT ID"):
            return 0, "11\n12\nnot-a-number\n13\n"
        return 0, ""

    ex = Executor(fake(handler), ExpectedDisruptions(), None)
    res = await ex.execute("kill_idle_mysql_connections", "db", {"idle_seconds": 45}, PROFILE)
    assert res.ok and "terminated 3 idle connection(s) (idle > 45 s)" in res.message
    assert [s for s in seen if s.startswith("KILL")] == ["KILL 11", "KILL 12", "KILL 13"]
    select = next(s for s in seen if s.startswith("SELECT ID"))
    assert "COMMAND = 'Sleep'" in select and "TIME > 45" in select
    assert "'system user'" in select  # replication / internal threads are never killed


async def test_kill_idle_mysql_failure_is_a_clear_failure():
    ex = Executor(fake(lambda *_: (1, "boom")), ExpectedDisruptions(), None)
    res = await ex.execute("kill_idle_mysql_connections", "db", {"idle_seconds": 5}, PROFILE)
    assert not res.ok and "mysql failed" in res.message


# ---- MongoDB ----


def test_mongo_command_uses_container_credentials_only():
    cmd = mongo_cmd("db.stats()")
    assert cmd[4] == "db.stats()"
    assert "MONGO_INITDB_ROOT_USERNAME" in cmd[2] and "secret" not in " ".join(cmd)


async def test_mongo_snapshot_parses_mongosh_json_even_with_noise():
    payload = {
        "current": 120, "available": 80, "cache_used": 500, "cache_max": 1000,
        "slow_ops": [{"opid": 7, "ns": "shop.orders", "op": "query", "secs": 42}],
        "slow_count": 1,
    }  # fmt: skip
    out = "Current Mongosh Log ID: abc\n" + json.dumps(payload) + "\n"
    snap = await mongo_snapshot(fake(lambda *_: (0, out)), "shop-docs")
    assert snap["connections"] == 120 and snap["max_connections"] == 200 and snap["ratio"] == 0.6
    assert snap["cache_ratio"] == 0.5 and snap["slow_count"] == 1
    assert snap["slow_operations"][0]["ns"] == "shop.orders"


async def test_mongo_snapshot_tolerates_odd_numbers_and_garbage():
    odd = json.dumps({"current": {"low": 3}, "available": None, "cache_used": 1, "cache_max": 0})
    snap = await mongo_snapshot(fake(lambda *_: (0, odd)), "shop-docs")
    assert snap["connections"] == 0 and snap["ratio"] is None and snap["cache_ratio"] is None
    assert "error" in await mongo_snapshot(fake(lambda *_: (0, "not json")), "shop-docs")
    assert "error" in await mongo_snapshot(fake(lambda *_: (1, "auth failed")), "shop-docs")


async def test_kill_slow_mongo_operations_spares_system_databases():
    seen: list[str] = []

    def handler(_name, cmd):
        seen.append(sql_of(cmd))
        return 0, "killed=2\n"

    ex = Executor(fake(handler), ExpectedDisruptions(), None)
    res = await ex.execute("kill_slow_mongo_operations", "docs", {"seconds": 20}, PROFILE)
    assert res.ok and res.message == "killed 2 operation(s) running > 20 s"
    js = seen[0]
    assert "secs_running: {$gt: 20}" in js and "(admin|local|config)" in js
    assert "db.killOp" in js


# ---- catalog, dry-run text, policy ----


def test_catalog_and_dry_run_text():
    assert get_spec("kill_idle_mysql_connections").risk == "low"
    assert get_spec("kill_slow_mongo_operations").risk == "medium"  # it interrupts user queries
    assert {"kill_idle_mysql_connections", "kill_slow_mongo_operations"} <= set(CATALOG)
    assert "idle > 60 s" in describe("kill_idle_mysql_connections", "db", {}, PROFILE)
    assert "running > 30 s" in describe("kill_slow_mongo_operations", "docs", {}, PROFILE)


# ---- offline root cause and plan ----


def rca(alert, service, **kw):
    return offline_rca(
        alert_name=alert,
        service=service,
        profile=PROFILE,
        logs=kw.get("logs", {"signals": []}),
        metrics=kw.get("metrics", {"anomalies": []}),
        changes={"containers": {}},
        knowledge={},
    )


@pytest.mark.parametrize(
    ("alert", "service"), [("MySQLConnectionsHigh", "db"), ("MongoConnectionsHigh", "docs")]
)
def test_connection_alerts_are_resource_exhaustion(alert, service):
    out = rca(alert, service)
    assert out["category"] == "resource_exhaustion" and out["affected_services"] == [service]


@pytest.mark.parametrize(("alert", "service"), [("MySQLDown", "db"), ("MongoDown", "docs")])
def test_down_alerts_are_dependency_down(alert, service):
    assert rca(alert, service)["category"] == "dependency_down"


def test_health_check_names_map_to_service_types():
    sigs = health_signals('{"mariadb": "error: x", "mongodb": "error: y"}', PROFILE, "health")
    assert {(s["id"], s["service"]) for s in sigs} == {
        ("mysql_unreachable", "db"),
        ("mongo_unreachable", "docs"),
    }


def test_plans_prefer_the_precise_fix_then_restart():
    mysql = candidate_actions(
        rca={"category": "resource_exhaustion", "affected_services": ["db"]},
        service="db",
        profile=PROFILE,
        changes={"containers": {}},
        datastores={"db": {"suggested_idle_seconds": 17}},
    )
    assert [(c["action"], c["params"]) for c in mysql] == [
        ("kill_idle_mysql_connections", {"idle_seconds": 17}),
        ("restart_container", {}),
    ]
    mongo = candidate_actions(
        rca={"category": "resource_exhaustion", "affected_services": ["docs"]},
        service="docs",
        profile=PROFILE,
        changes={"containers": {}},
        datastores={"docs": {"slow_count": 2, "suggested_slow_seconds": 30}},
    )
    assert mongo[0]["action"] == "kill_slow_mongo_operations"
    assert [c["action"] for c in allowlisted(mongo, PROFILE)][-1] == "restart_container"
    # nothing slow to kill: do not propose killing anything
    quiet = candidate_actions(
        rca={"category": "resource_exhaustion", "affected_services": ["docs"]},
        service="docs",
        profile=PROFILE,
        changes={"containers": {}},
        datastores={"docs": {"slow_count": 0}},
    )
    assert [c["action"] for c in quiet] == ["restart_container"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("ERROR 1040 (HY000): Too many connections", "mysql_too_many"),
        ("Can't connect to MySQL server on 'db' (111)", "mysql_unreachable"),
        ("pymongo.errors.ServerSelectionTimeoutError: db:27017: connection refused",
         "mongo_unreachable"),
        ("MongoServerSelectionError: connect ECONNREFUSED", "mongo_unreachable"),
    ],
)  # fmt: skip
def test_log_signatures(line, expected):
    from autoops.agents.heuristics import scan_logs

    signals, _, _ = scan_logs([line], "api", PROFILE)
    ids = {s["id"] for s in signals}
    assert expected in ids, ids


async def test_wizard_discovers_mysql_mariadb_and_mongo_with_safe_defaults(harness):
    h = harness
    for name, image, svc in [
        ("shop-db-1", "mysql:8.4", "db"),
        ("shop-legacy-1", "mariadb:11", "legacy"),
        ("shop-docs-1", "mongo:8", "docs"),
        ("shop-app-1", "ghcr.io/me/shop:1", "app"),
    ]:
        h.docker.add(
            name,
            image=image,
            labels={"com.docker.compose.project": "shop", "com.docker.compose.service": svc},
        )
    draft = (await h.client.post("/projects/discover", json={"compose_project": "shop"})).json()
    types = {n: s["type"] for n, s in draft["services"].items()}
    assert types == {"db": "mysql", "legacy": "mysql", "docs": "mongo", "app": "app"}
    rules = {
        (r["action"], tuple(sorted(r["targets"])), r["approval"]) for r in draft["remediation"]
    }
    assert ("kill_idle_mysql_connections", ("db", "legacy"), "auto") in rules
    assert ("kill_slow_mongo_operations", ("docs",), "human") in rules
    # databases are restarted only with a human (stateful services)
    assert ("restart_container", ("db", "docs", "legacy"), "human") in rules
    assert draft["services"]["db"]["critical"] and draft["services"]["docs"]["critical"]
    assert (await h.client.post("/projects", json=draft)).status_code == 201
