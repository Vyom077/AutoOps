"""AutoOps joins the Docker networks of the projects it watches."""

from __future__ import annotations

import pytest

from tests.fakes import FakeDocker

NET = "demo-target_default"


def joins(docker: FakeDocker) -> list[tuple[str, ...]]:
    return [c for c in docker.calls if c[0] == "connect_network"]


def leaves(docker: FakeDocker) -> list[tuple[str, ...]]:
    return [c for c in docker.calls if c[0] == "disconnect_network"]


@pytest.fixture
def docker_with_self(registry) -> FakeDocker:
    docker = FakeDocker.for_profile(registry.get("demo-target"))  # type: ignore[arg-type]
    docker.add_self("autoops", ["autoops-net"])
    return docker


async def test_network_info_lists_project_networks(harness_factory, docker_with_self):
    async for h in harness_factory(docker=docker_with_self):
        body = (await h.client.get("/projects/demo-target/network")).json()
        assert body["self_container"] == "autoops"
        [net] = body["networks"]
        assert net["name"] == NET and net["joined"] is False
        assert len(net["containers"]) == 5 and "demo-target-api" in net["containers"]
        assert (await h.client.get("/projects/nope/network")).status_code == 404


async def test_join_and_leave_are_idempotent(harness_factory, docker_with_self):
    async for h in harness_factory(docker=docker_with_self):
        r = await h.client.post("/projects/demo-target/network/join")
        assert r.status_code == 200
        assert r.json()["networks"][0]["joined"] is True
        assert joins(h.docker) == [("connect_network", "autoops", NET)]
        assert NET in h.docker.containers["autoops"].networks

        await h.client.post("/projects/demo-target/network/join")  # again: nothing to do
        assert len(joins(h.docker)) == 1

        r = await h.client.post("/projects/demo-target/network/leave")
        assert r.json()["networks"][0]["joined"] is False
        assert leaves(h.docker) == [("disconnect_network", "autoops", NET)]
        await h.client.post("/projects/demo-target/network/leave")
        assert len(leaves(h.docker)) == 1
        # the project's own containers were never touched
        assert all(NET in c.networks for n, c in h.docker.containers.items() if n != "autoops")
        audit = (await h.client.get("/audit")).json()
        assert {"network_join", "network_leave"} <= {a["action"] for a in audit}


async def test_never_leaves_the_shared_network_or_touches_default_networks(
    harness_factory, docker_with_self
):
    docker_with_self.containers["demo-target-api"].networks += ["autoops-net", "bridge"]
    docker_with_self.containers["demo-target-web"].networks.append("host")
    async for h in harness_factory(docker=docker_with_self):
        body = (await h.client.get("/projects/demo-target/network")).json()
        assert [n["name"] for n in body["networks"]] == ["autoops-net", NET]  # bridge/host hidden
        assert body["networks"][0]["joined"] is True  # already on the shared network
        await h.client.post("/projects/demo-target/network/join")
        assert [c[2] for c in joins(h.docker)] == [NET]  # not bridge, not host, not twice
        body = (await h.client.post("/projects/demo-target/network/leave")).json()
        assert [c[2] for c in leaves(h.docker)] == [NET]  # autoops-net stays
        assert {n["name"]: n["joined"] for n in body["networks"]} == {
            "autoops-net": True,
            NET: False,
        }


async def test_not_containerized_cannot_join(harness):
    body = (await harness.client.get("/projects/demo-target/network")).json()
    assert body["self_container"] is None
    r = await harness.client.post("/projects/demo-target/network/join")
    assert r.status_code == 409 and "not running in a container" in r.json()["detail"]
    assert (await harness.client.post("/projects/demo-target/network/leave")).status_code == 409


async def test_docker_failure_is_a_clear_error(harness_factory, docker_with_self):
    async for h in harness_factory(docker=docker_with_self):
        h.docker.fail_network = "permission denied"
        r = await h.client.post("/projects/demo-target/network/join")
        assert r.status_code == 502 and "permission denied" in r.json()["detail"]


SHOP = {
    "project": "shop",
    "services": {"api": {"container": "shop-api"}},
    "remediation": [],
}


async def test_auto_join_at_startup_and_on_create_update_enable(harness_factory, docker_with_self):
    docker_with_self.add("shop-api", networks=["shop_default"])
    docker_with_self.add("off-api", networks=["off_default"])
    async for h in harness_factory(docker=docker_with_self, auto_join_networks=True):
        assert [c[2] for c in joins(h.docker)] == [NET]  # enabled project joined at startup

        r = await h.client.post("/projects", json=SHOP)
        assert r.status_code == 201
        assert "shop_default" in h.docker.containers["autoops"].networks  # joined on create

        off = {"project": "off", "services": {"api": {"container": "off-api"}}, "enabled": False}
        await h.client.post("/projects", json=off)
        assert "off_default" not in h.docker.containers["autoops"].networks  # disabled: no join

        await h.client.put("/projects/off", json={**off, "enabled": True})
        assert "off_default" in h.docker.containers["autoops"].networks  # joined on enable

        h.docker.containers["shop-api"].networks.append("shop_extra")
        await h.client.put("/projects/shop", json=SHOP)
        assert "shop_extra" in h.docker.containers["autoops"].networks  # joined on update


async def test_auto_join_failures_are_never_fatal(harness_factory, docker_with_self, caplog):
    docker_with_self.fail_network = "daemon said no"
    docker_with_self.add("shop-api", networks=["shop_default"])
    async for h in harness_factory(docker=docker_with_self, auto_join_networks=True):
        assert (await h.client.get("/health")).status_code == 200  # startup survived
        r = await h.client.post("/projects", json=SHOP)
        assert r.status_code == 201
        assert any("auto-join" in rec.getMessage() for rec in caplog.records)


async def test_auto_join_can_be_switched_off(harness_factory, docker_with_self):
    async for h in harness_factory(docker=docker_with_self, auto_join_networks=False):
        await h.client.post("/projects", json=SHOP)
        assert joins(h.docker) == []


async def test_auto_join_does_nothing_outside_a_container(harness_factory, registry):
    docker = FakeDocker.for_profile(registry.get("demo-target"))  # type: ignore[arg-type]
    async for h in harness_factory(docker=docker, auto_join_networks=True):
        assert joins(h.docker) == []
