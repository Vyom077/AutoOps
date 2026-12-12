# ruff: noqa: B023
"""Deploy the merged fix from the dashboard: fetch -> build -> replace -> health -> verify,
with rollback, cancel, observe mode, the webhook method and a redacted, capped log.

GitHub and Docker are fakes (tests/fakes.py). The real Docker build / recreate path was also run
against a real daemon (see docs/DEPLOY.md)."""

from __future__ import annotations

import asyncio
import io
import tarfile

import httpx
import pytest

from autoops.db import Incident
from autoops.tools.archive import ArchiveError, build_context, has_file
from tests.fakes import FakeOpenAI

REPO = "https://api.github.com/repos/datascience-spec/autoops-vyom"
SHA = "abc1234def5678abc1234def5678abc1234def56"


def make_tar(files: dict[str, str], top: str = "datascience-spec-autoops-vyom-abc1234") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        root = tarfile.TarInfo(top)
        root.type = tarfile.DIRTYPE
        tar.addfile(root)
        for path, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


SOURCE_TREE = {
    "README.md": "hi",
    "demo-target/api/Dockerfile": "FROM python:3.13\nCOPY app.py .\n",
    "demo-target/api/app.py": "print('fixed')\n",
    "demo-target/web/index.html": "<html/>",
}


def github_deploy_routes(h, *, merged=True, archive=None, archive_status=200, calls=None):
    calls = calls if calls is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/repos/datascience-spec/autoops-vyom")
        calls.append((request.method, path))
        if path.startswith("/pulls/"):
            return httpx.Response(
                200,
                json={
                    "state": "closed" if merged else "open",
                    "merged": merged,
                    "merged_at": "2026-11-02T10:00:00Z" if merged else None,
                    "merged_by": {"login": "vyom"} if merged else None,
                    "merge_commit_sha": SHA if merged else None,
                    "base": {"ref": "main"},
                    "title": "Fix",
                },
            )
        if path.startswith("/tarball/"):
            if archive_status != 200:
                return httpx.Response(archive_status, json={"message": "nope"})
            return httpx.Response(200, content=archive or make_tar(SOURCE_TREE))
        return httpx.Response(404)

    h.http.routes[REPO] = handler
    return calls


async def setup(
    h, *, method="build", merged=True, mode=None, deploy_extra=None, token=True, **routes
):
    """A project with a deploy config and an escalated incident whose fix PR is merged."""
    project = (await h.client.get("/projects/demo-target")).json()
    deploy = {"method": method, "context": "demo-target/api", "health_timeout_seconds": 1}
    deploy.update(deploy_extra or {})
    project["services"]["api"]["deploy"] = deploy
    if mode:
        project["mode_override"] = mode
    r = await h.client.put("/projects/demo-target", json=project)
    assert r.status_code == 200, r.text
    if token:
        await h.client.put("/settings", json={"integrations": {"github_token": "tok"}})
    calls = github_deploy_routes(h, merged=merged, **routes)
    h.docker.containers["demo-target-api"].image_id = "sha256:old1"  # what runs today
    labels = {
        "pull_request": "https://github.com/datascience-spec/autoops-vyom/pull/7",
        "pr_state": "merged" if merged else "open",
    }
    if merged:
        labels["pr_merge_sha"] = SHA
    async with h.services.db.session() as session:
        inc = Incident(
            fingerprint="fp-deploy",
            title="code bug",
            alert_name="HighErrorRate",
            project="demo-target",
            service="api",
            severity="critical",
            status="escalated",
            source="alertmanager",
            labels=labels,
            started_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
            run_count=1,
        )
        session.add(inc)
        await session.commit()
        incident_id = inc.id
    return incident_id, calls


async def deploy(h, incident_id):
    r = await h.client.post(f"/incidents/{incident_id}/deploy")
    assert r.status_code == 201, r.text
    dep = r.json()
    await h.services.deployments.wait(dep["id"])
    return (await h.client.get(f"/deployments/{dep['id']}")).json()


def step_status(dep):
    return {s["id"]: s["status"] for s in dep["steps"]}


# ----------------------------------------------------------------- archive helper


def test_build_context_reroots_a_subdirectory_and_drops_unsafe_members():
    ctx = build_context(make_tar(SOURCE_TREE), "demo-target/api")
    with tarfile.open(fileobj=io.BytesIO(ctx), mode="r:gz") as tar:
        names = sorted(m.name for m in tar if m.isreg())
    assert names == ["Dockerfile", "app.py"]
    assert has_file(ctx, "Dockerfile") and not has_file(ctx, "README.md")
    whole = build_context(make_tar(SOURCE_TREE), ".")
    assert has_file(whole, "demo-target/api/Dockerfile")


def test_build_context_errors_are_plain():
    with pytest.raises(ArchiveError, match="no files found in `nope`"):
        build_context(make_tar(SOURCE_TREE), "nope")
    with pytest.raises(ArchiveError, match="cannot read"):
        build_context(b"not a tarball", ".")
    evil = io.BytesIO()
    with tarfile.open(fileobj=evil, mode="w:gz") as tar:
        info = tarfile.TarInfo("top/../../etc/passwd")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ArchiveError, match="unsafe"):
        build_context(evil.getvalue(), ".")


def test_symlinks_never_enter_the_build_context():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        link = tarfile.TarInfo("top/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
        data = b"x"
        f = tarfile.TarInfo("top/Dockerfile")
        f.size = 1
        tar.addfile(f, io.BytesIO(data))
    ctx = build_context(buf.getvalue(), ".")
    with tarfile.open(fileobj=io.BytesIO(ctx), mode="r:gz") as tar:
        assert [m.name for m in tar] == ["Dockerfile"]


# ----------------------------------------------------------------- the happy path


async def test_deploy_builds_replaces_verifies_and_resolves_the_incident(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, calls = await setup(h)
        plan = (await h.client.get(f"/incidents/{incident_id}/deploy-plan")).json()
        assert plan["can_deploy"] is True and plan["method"] == "build"
        assert plan["commit"] == SHA and plan["container"] == "demo-target-api"
        assert plan["context"] == "demo-target/api" and plan["auto_rollback"] is True

        dep = await deploy(h, incident_id)
        assert dep["status"] == "succeeded", dep["error"]
        assert step_status(dep) == {
            "preflight": "done", "fetch": "done", "build": "done",
            "replace": "done", "health": "done", "verify": "done",
        }  # fmt: skip
        assert dep["incident_resolved"] is True and dep["commit_sha"] == SHA
        assert dep["image_before"] != dep["image_after"] and dep["image_after"].startswith(
            "sha256:built"
        )
        assert "Downloading GitHub source archive" in dep["log"] and "Built" in dep["log"]
        # the build context was the api folder only, tagged like the running image
        tag, dockerfile, ctx = h.docker.build_contexts[0]
        assert dockerfile == "Dockerfile" and tag == "api:latest"
        assert has_file(ctx, "app.py") and not has_file(ctx, "README.md")
        assert ("recreate", "demo-target-api") in [c[:2] for c in h.docker.calls]
        inc = (await h.client.get(f"/incidents/{incident_id}")).json()
        assert inc["status"] == "resolved"
        assert any("Deploy the merged fix" in s["title"] for s in inc["steps"])
        # stored: listing, detail with the log, and audit
        listed = (await h.client.get("/deployments", params={"incident_id": incident_id})).json()
        assert [d["id"] for d in listed] == [dep["id"]] and listed[0]["log"] is None
        audit = (await h.client.get("/audit")).json()
        assert {"deploy_start", "deploy_succeeded"} <= {a["action"] for a in audit}
        assert not [p for p in calls if p[0] == "POST"]  # nothing was written to Git


async def test_events_stream_steps_and_log_lines(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        queue = h.services.bus.subscribe()
        dep = await deploy(h, incident_id)
        seen = []
        while not queue.empty():
            seen.append(queue.get_nowait())
        kinds = {e.type for e in seen}
        assert {"deployment.updated", "deployment.log"} <= kinds
        lines = [e.data["line"] for e in seen if e.type == "deployment.log"]
        assert any(ln.startswith("==> Build the image") for ln in lines)
        assert all(e.data["id"] == dep["id"] for e in seen if e.type == "deployment.log")
        updated = [e.data for e in seen if e.type == "deployment.updated"]
        assert updated[-1]["status"] == "succeeded" and "log" in updated[-1]
        assert updated[-1]["log"] is None  # the full log is fetched, not pushed on every change


# ----------------------------------------------------------------- failures leave things safe


async def test_a_failed_build_never_touches_the_running_container(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        h.docker.build_error = "The command '/bin/sh -c pip install x' returned a non-zero code: 1"
        before = h.docker.containers["demo-target-api"].image_id
        dep = await deploy(h, incident_id)
        assert dep["status"] == "failed" and "The build failed" in dep["error"]
        assert "running service was not touched" in dep["error"]
        assert step_status(dep)["build"] == "failed" and step_status(dep)["replace"] == "pending"
        assert not [c for c in h.docker.calls if c[0] == "recreate"]
        assert h.docker.containers["demo-target-api"].image_id == before
        inc = (await h.client.get(f"/incidents/{incident_id}")).json()
        assert inc["status"] == "escalated"  # still open
        # a failed run does not block the next one
        h.docker.build_error = None
        assert (await deploy(h, incident_id))["status"] == "succeeded"


async def test_source_download_and_missing_dockerfile_are_plain_failures(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h, archive_status=404)
        dep = await deploy(h, incident_id)
        assert dep["status"] == "failed" and "Could not download the source" in dep["error"]
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h, archive=make_tar({"demo-target/api/app.py": "x"}))
        dep = await deploy(h, incident_id)
        assert "`Dockerfile` was not found in the build context `demo-target/api`" in dep["error"]


async def test_unhealthy_new_version_is_rolled_back_automatically(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        h.docker.bad_images.add("api:latest")  # the new image comes up unhealthy
        before = h.docker.containers["demo-target-api"].image_id
        dep = await deploy(h, incident_id)
        assert dep["status"] == "rolled_back"
        assert (
            "not healthy" in dep["error"] and "Rolled back to the previous version" in dep["error"]
        )
        assert "healthy again" in dep["error"]
        assert h.docker.containers["demo-target-api"].image_id == before  # the old one runs again
        assert step_status(dep)["health"] == "failed" and step_status(dep)["verify"] == "skipped"
        inc = (await h.client.get(f"/incidents/{incident_id}")).json()
        assert inc["status"] == "escalated"
        assert any("rolled back" in s["summary"] for s in inc["steps"])


async def test_without_auto_rollback_the_failure_is_left_for_a_human(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h, deploy_extra={"auto_rollback": False})
        h.docker.bad_images.add("api:latest")
        dep = await deploy(h, incident_id)
        assert dep["status"] == "failed" and "Auto-rollback is off" in dep["error"]
        assert dep["can_rollback"] is True
        # the manual rollback from the console restores the previous image
        r = await h.client.post(f"/deployments/{dep['id']}/rollback")
        assert r.status_code == 201
        await h.services.deployments.wait(r.json()["id"])
        rb = (await h.client.get(f"/deployments/{r.json()['id']}")).json()
        assert rb["status"] == "succeeded" and rb["method"] == "rollback"
        assert rb["rollback_of"] == dep["id"] and rb["image_after"] == dep["image_before"]
        assert h.docker.containers["demo-target-api"].image_id == dep["image_before"]


# ----------------------------------------------------------------- refusals


async def test_observe_mode_refuses(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h, mode="observe")
        plan = (await h.client.get(f"/incidents/{incident_id}/deploy-plan")).json()
        assert plan["can_deploy"] is False and plan["reason_code"] == "observe"
        r = await h.client.post(f"/incidents/{incident_id}/deploy")
        assert r.status_code == 409 and "Observe mode never acts" in r.json()["detail"]["message"]
        assert not h.docker.build_contexts


async def test_not_merged_is_refused_even_if_a_label_says_merged(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h, merged=False)
        r = await h.client.post(f"/incidents/{incident_id}/deploy")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_merged"
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, calls = await setup(h)  # the label says merged
        github_deploy_routes(h, merged=False)  # but the Git host says open
        r = await h.client.post(f"/incidents/{incident_id}/deploy")
        assert r.status_code == 409 and "not merged" in r.json()["detail"]["message"]


async def test_no_deploy_method_says_where_to_configure_it(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h, method="none")
        plan = (await h.client.get(f"/incidents/{incident_id}/deploy-plan")).json()
        assert plan["reason_code"] == "no_config"
        assert "Projects → demo-target → api → Deploy" in plan["reason"]
        r = await h.client.post(f"/incidents/{incident_id}/deploy")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "no_config"


async def test_only_one_deployment_per_service_at_a_time(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        gate = asyncio.Event()
        real = h.docker.build_image

        async def slow(*a, **k):
            await gate.wait()  # noqa: B023
            return await real(*a, **k)  # noqa: B023

        h.docker.build_image = slow
        first = await h.client.post(f"/incidents/{incident_id}/deploy")
        assert first.status_code == 201
        second = await h.client.post(f"/incidents/{incident_id}/deploy")
        assert second.status_code == 409 and second.json()["detail"]["code"] == "in_progress"
        plan = (await h.client.get(f"/incidents/{incident_id}/deploy-plan")).json()
        assert plan["can_deploy"] is False and plan["active_deployment_id"] == first.json()["id"]
        gate.set()
        await h.services.deployments.wait(first.json()["id"])


async def test_cancel_before_the_replace_step_changes_nothing(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        gate = asyncio.Event()
        real = h.docker.build_image

        async def slow(*a, **k):
            await gate.wait()  # noqa: B023
            return await real(*a, **k)  # noqa: B023

        h.docker.build_image = slow
        dep = (await h.client.post(f"/incidents/{incident_id}/deploy")).json()
        for _ in range(100):  # wait until the build step is running
            cur = (await h.client.get(f"/deployments/{dep['id']}")).json()
            if step_status(cur).get("build") == "running":
                break
            await asyncio.sleep(0.02)
        assert cur["can_cancel"] is True
        assert (await h.client.post(f"/deployments/{dep['id']}/cancel")).status_code == 200
        gate.set()
        await h.services.deployments.wait(dep["id"])
        done = (await h.client.get(f"/deployments/{dep['id']}")).json()
        assert done["status"] == "cancelled" and "was not touched" in done["error"]
        assert not [c for c in h.docker.calls if c[0] == "recreate"]
        # too late once finished
        late = await h.client.post(f"/deployments/{dep['id']}/cancel")
        assert late.status_code == 409


# ----------------------------------------------------------------- other methods, hygiene


async def test_pull_method_pulls_the_ci_image_and_replaces(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(
            h, method="pull", deploy_extra={"image": "registry.example/shop-api:stable"}
        )
        h.docker.pull_error = "manifest unknown"
        failed = await deploy(h, incident_id)
        assert failed["status"] == "failed"
        assert "The pull failed: manifest unknown" in failed["error"]
        h.docker.pull_error = None
        dep = await deploy(h, incident_id)
        assert dep["status"] == "succeeded", dep["error"]
        assert h.docker.pulled == ["registry.example/shop-api:stable"]
        assert h.docker.containers["demo-target-api"].image == "registry.example/shop-api:stable"
        assert "fetch" not in step_status(dep)


async def test_webhook_method_posts_with_the_token_and_waits_for_the_new_container(
    harness_factory,
):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(
            h,
            method="webhook",
            deploy_extra={
                "webhook_url": "https://ci.example/hooks/deploy?secret=zzz",
                "webhook_token": "hook-token-1",
            },
        )
        posted = []

        def hook(request: httpx.Request) -> httpx.Response:
            posted.append(request)
            # the pipeline replaces the container a moment later
            h.docker.containers["demo-target-api"].image_id = "sha256:from-ci"
            return httpx.Response(202, text="queued")

        h.http.routes["https://ci.example/hooks/deploy"] = hook
        dep = await deploy(h, incident_id)
        assert dep["status"] == "succeeded", dep["error"]
        assert posted[0].headers["authorization"] == "Bearer hook-token-1"
        body = posted[0].read().decode()
        assert SHA in body and "demo-target" in body
        assert "secret=zzz" not in dep["log"] and "hook-token-1" not in dep["log"]
        assert "A new container is running" in dep["log"]
        assert [c for c in h.docker.calls if c[0] == "recreate"] == []  # AutoOps did not replace it
        # the token is write-only
        project = (await h.client.get("/projects/demo-target")).json()
        dp = project["services"]["api"]["deploy"]
        assert dp["webhook_token_set"] is True and "webhook_token" not in dp
        # and survives an edit that omits it
        assert (await h.client.put("/projects/demo-target", json=project)).status_code == 200
        assert (
            h.services.projects.get("demo-target").services["api"].deploy.webhook_token
            == "hook-token-1"
        )


async def test_webhook_failure_and_no_new_container(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(
            h, method="webhook", deploy_extra={"webhook_url": "https://ci.example/hook"}
        )
        h.http.routes["https://ci.example/hook"] = lambda r: httpx.Response(500)
        dep = await deploy(h, incident_id)
        assert dep["status"] == "failed" and "answered HTTP 500" in dep["error"]
        h.http.routes["https://ci.example/hook"] = lambda r: httpx.Response(200)
        dep = await deploy(h, incident_id)  # accepted, but nothing is replaced
        assert dep["status"] == "failed" and "no new container appeared" in dep["error"]


async def test_secrets_in_build_output_are_masked_and_the_log_is_capped(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        h.docker.build_lines = [
            "Step 4/9 : ENV OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwx",
            "fetching https://user:hunter2@pypi.example/simple",
        ] + [f"noise {i} " + "x" * 1500 for i in range(1600)]
        dep = await deploy(h, incident_id)
        assert "sk-proj-abcdefghij" not in dep["log"] and "hunter2" not in dep["log"]
        assert "[log truncated at 2 MB]" in dep["log"]
        assert len(dep["log"]) < 2_100_000


async def test_a_deployment_interrupted_by_a_restart_is_marked_failed(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(None)):
        incident_id, _ = await setup(h)
        from autoops.db import Deployment

        async with h.services.db.session() as session:
            session.add(
                Deployment(
                    id="dep-stale", incident_id=incident_id, project="demo-target",
                    service="api", method="build", status="running",
                    steps=[{"id": "build", "title": "Build", "status": "running"}],
                )
            )  # fmt: skip
            await session.commit()
        await h.services.deployments.recover()
        stale = (await h.client.get("/deployments/dep-stale")).json()
        assert stale["status"] == "failed" and "restarted" in stale["error"]
        assert (await h.client.get("/deployments/nope")).status_code == 404
