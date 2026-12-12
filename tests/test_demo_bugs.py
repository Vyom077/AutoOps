"""The seeded demo code bugs: each must really fail the way its chaos scenario says (so the demo
works), normal requests must keep working (so only the bug is blamed), and the re-arm script must
put the bugs back safely.

The bug-armed source lives in demo-target/bugs/app.armed.py. demo-target/api/app.py is what runs and
loses a bug whenever AutoOps's fix PR for it is merged, so only the armed copy is tested."""

from __future__ import annotations

import importlib.util
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
ARMED = ROOT / "demo-target" / "bugs" / "app.armed.py"
SCENARIOS = sorted((ROOT / "chaos" / "scenarios").glob("code-bug*.yaml"))


class FakeConn:
    """Answers the demo app's SQL by matching a fragment of the query."""

    async def fetch(self, sql, *args):
        if "FROM cart_items" in sql:  # carts 1 and 2 have items, cart 3 is empty
            return [{"name": "keyboard", "price": 49.0, "quantity": 2}] if args[0] in (1, 2) else []
        if "lower(name) LIKE" in sql:
            return [{"id": 2, "name": "mouse", "price": 19.0}]
        return []

    async def fetchrow(self, sql, *args):
        if "FROM orders WHERE id" in sql:
            if args[0] == 1:
                return {"id": 1, "product_id": 2, "quantity": 1, "created_at": "2026-11-02"}
            return None  # unknown order
        return None

    async def fetchval(self, sql, *args):
        return 49.0 if "FROM products WHERE id" in sql else None


class FakePool:
    def acquire(self, timeout=None):
        class Ctx:
            async def __aenter__(self):
                return FakeConn()

            async def __aexit__(self, *exc):
                return False

        return Ctx()


@pytest.fixture(scope="module")
def demo_app():
    spec = importlib.util.spec_from_file_location("demo_app_armed", ARMED)
    module = importlib.util.module_from_spec(spec)
    sys.modules["demo_app_armed"] = module
    spec.loader.exec_module(module)
    module.app.state.pg = FakePool()
    return module


@pytest.fixture
def client(demo_app):
    # no `with`: the lifespan (real Postgres / Redis) must not run
    return TestClient(demo_app.app, raise_server_exceptions=False)


# (path that triggers the bug, path of the same route that works)
CASES = {
    "carts": ("/carts/3/summary", "/carts/1/summary"),
    "search": ("/products/search?q=mouse", "/products/search?q=mouse&min_price=10"),
    "order": ("/orders/999999", "/orders/1"),
    "loyalty": ("/customers/7/loyalty?points=450", "/customers/7/loyalty?points=250"),
    "checkout": ("/checkout/preview?product_id=1&qty=3", "/checkout/preview?product_id=1"),
    "delivery": (
        "/delivery-estimate?ship_date=2026-11-02T10:30:00",
        "/delivery-estimate?ship_date=2026-11-02",
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_the_bug_fails_and_normal_requests_work(client, name):
    bad, good = CASES[name]
    assert client.get(bad).status_code == 500, f"{bad} should hit the seeded bug"
    ok = client.get(good)
    assert ok.status_code == 200, f"{good} should work: {ok.text}"


def test_responses_of_the_working_paths(client):
    assert client.get("/customers/7/loyalty?points=250").json()["tier"] == "gold"
    assert client.get("/customers/7/loyalty?points=0").json()["tier"] == "bronze"
    assert client.get("/checkout/preview?product_id=1").json()["total"] == 53.99
    assert client.get("/delivery-estimate?ship_date=2026-11-02").json()["eta"] == "2026-11-05"
    assert (
        client.get("/products/search?q=mouse&min_price=10").json()["results"][0]["name"] == "mouse"
    )


def test_new_routes_are_not_shadowed_by_path_parameters(demo_app):
    """`/products/search` declared after `/products/{product_id}` would answer 422, not crash."""
    paths = [getattr(r, "path", "") for r in demo_app.app.routes]
    assert paths.index("/products/search") < paths.index("/products/{product_id}")
    assert paths.index("/orders/export") < paths.index("/orders/{order_id}")


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda p: p.stem)
def test_every_code_bug_scenario_triggers_a_bug(client, scenario):
    spec = yaml.safe_load(scenario.read_text())
    assert spec["expected_alerts"] == ["HighErrorRate"]
    assert spec["expected_fix"] == "open_pull_request"
    [load] = [s for s in spec["inject"] if s["type"] == "http_load"]
    path = re.sub(r"^https?://[^/]+", "", load["url"])
    assert client.get(path).status_code == 500, f"{scenario.name}: {path} does not crash"
    # enough errors on top of the 2 rps of normal shopper traffic to pass the 20 % alert threshold
    assert load["rps"] / (load["rps"] + 2) > 0.2 and load["seconds"] >= 60


def test_there_is_one_scenario_per_bug():
    assert len(SCENARIOS) == len(CASES) == 6


# --- scripts/rearm-bugs.sh -----------------------------------------------------------------


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def rearm_repo(tmp_path):
    """A 'GitHub' bare repo + a clone with the demo files, and a fake `docker` on PATH."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(remote), str(work))
    for cmd in (("config", "user.email", "t@t"), ("config", "user.name", "t")):
        git(work, *cmd)
    (work / "demo-target" / "api").mkdir(parents=True)
    (work / "demo-target" / "bugs").mkdir(parents=True)
    (work / "scripts").mkdir()
    script = work / "scripts" / "rearm-bugs.sh"
    script.write_text((ROOT / "scripts" / "rearm-bugs.sh").read_text())
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    (work / "demo-target" / "bugs" / "app.armed.py").write_text("BUGGY = True\n")
    (work / "demo-target" / "api" / "app.py").write_text("BUGGY = False  # fixed by a PR\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "init")
    git(work, "push", "-q", "origin", "main")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\necho "docker $@" >> "$DOCKER_LOG"\n')
    docker.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/local/bin",
        "DOCKER_LOG": str(tmp_path / "docker.log"),
        "HOME": str(tmp_path),
    }
    return work, remote, env


def run_rearm(work, env, check=False):
    return subprocess.run(
        ["bash", "scripts/rearm-bugs.sh"], cwd=work, env=env, capture_output=True, text=True,
        check=check,
    )  # fmt: skip


def test_rearm_commits_pushes_and_rebuilds(rearm_repo):
    work, remote, env = rearm_repo
    r = run_rearm(work, env, check=True)
    assert "Re-armed" in r.stdout
    assert (work / "demo-target" / "api" / "app.py").read_text() == "BUGGY = True\n"
    assert git(remote, "show", "main:demo-target/api/app.py") == "BUGGY = True"  # on "GitHub"
    assert git(work, "log", "-1", "--format=%s") == "demo: re-arm the seeded code bugs"
    assert "up -d --build api" in Path(env["DOCKER_LOG"]).read_text()


def test_rearm_is_a_no_op_when_already_armed(rearm_repo):
    work, remote, env = rearm_repo
    run_rearm(work, env, check=True)
    before = git(work, "rev-parse", "HEAD")
    r = run_rearm(work, env, check=True)
    assert "already armed" in r.stdout
    assert git(work, "rev-parse", "HEAD") == before  # no new commit


def test_rearm_refuses_the_wrong_branch_and_uncommitted_changes(rearm_repo):
    work, remote, env = rearm_repo
    git(work, "checkout", "-q", "-b", "feature")
    r = run_rearm(work, env)
    assert r.returncode != 0 and "Switch first" in r.stderr
    git(work, "checkout", "-q", "main")
    (work / "demo-target" / "api" / "app.py").write_text("local edit\n")
    r = run_rearm(work, env)
    assert r.returncode != 0 and "uncommitted changes" in r.stderr
    assert (work / "demo-target" / "api" / "app.py").read_text() == "local edit\n"  # untouched
