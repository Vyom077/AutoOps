"""Deploy a merged fix from the dashboard, with a live log.

A merged pull request changes the repository, not the running service. This module lets a human
press **Deploy this fix** and watch AutoOps do it:

* ``build``   fetch the merged commit from the Git host, build an image from the service's build
              context (sent to the Docker daemon; nothing is read from the host), replace the
              container;
* ``pull``    pull the image your CI published, replace the container;
* ``webhook`` call your deploy hook (CI/CD, Portainer, Coolify ...) and wait for the new container.

Then it waits for the service to be healthy and rolls back to the previous image if it is not
(when ``auto_rollback`` is on). The incident is resolved only on evidence (the PR watcher's
recovery checks), exactly like a deployment done by hand.

The click is the human approval: nothing here ever runs on its own, and Observe mode refuses it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pydantic import BaseModel
from sqlalchemy import select

from autoops.audit import audit
from autoops.config import Mode
from autoops.db import (
    ACTIVE_DEPLOYMENT_STATUSES,
    Deployment,
    DeploymentStatus,
    now,
)
from autoops.profiles import Deploy, ProjectProfile, Service
from autoops.redact import redact
from autoops.remediation import policy
from autoops.tools.archive import ArchiveError, build_context, has_file
from autoops.tools.docker import DockerError
from autoops.tools.git import GitError, client_for, parse_pr_url

if TYPE_CHECKING:
    from autoops.services import Services

log = logging.getLogger(__name__)

MAX_LOG_BYTES = 2_000_000
MAX_LINE = 2000
BUILD_TIMEOUT_SECONDS = 1200


class DeployRefused(Exception):
    """The request cannot start (HTTP 404/409): `message` says what to do about it."""

    def __init__(self, message: str, status: int = 409, code: str = "refused"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class _Failed(Exception):
    pass


class _Cancelled(Exception):
    pass


# ---------------------------------------------------------------------------- API shapes


class DeployStepOut(BaseModel):
    id: str
    title: str
    status: str  # pending | running | done | warning | failed | skipped
    started_at: datetime | None = None
    finished_at: datetime | None = None


class DeploymentOut(BaseModel):
    id: str
    incident_id: str | None
    project: str
    service: str
    container: str
    method: str  # build | pull | webhook | rollback
    status: str  # queued | running | succeeded | failed | rolled_back | cancelled
    steps: list[DeployStepOut]
    repo_url: str | None
    commit_sha: str | None
    image_before: str | None
    image_after: str | None
    error: str | None
    auto_rollback: bool
    incident_resolved: bool
    rollback_of: str | None
    started_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    can_rollback: bool
    can_cancel: bool
    log: str | None = None  # only on GET /deployments/{id}

    @classmethod
    def of(
        cls, row: Deployment, *, with_log: bool = False, cancellable: bool = False
    ) -> DeploymentOut:
        end = row.finished_at or (now() if row.started_at else None)
        duration = (end - row.started_at).total_seconds() if row.started_at and end else None
        replaced = bool(
            row.image_before and row.image_after and row.image_before != row.image_after
        )
        return cls(
            id=row.id,
            incident_id=row.incident_id,
            project=row.project,
            service=row.service,
            container=row.container,
            method=row.method,
            status=row.status,
            steps=[DeployStepOut.model_validate(s) for s in (row.steps or [])],
            repo_url=row.repo_url,
            commit_sha=row.commit_sha,
            image_before=row.image_before,
            image_after=row.image_after,
            error=row.error,
            auto_rollback=bool(row.auto_rollback),
            incident_resolved=bool(row.incident_resolved),
            rollback_of=row.rollback_of,
            started_by=row.started_by,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
            duration_seconds=round(duration, 1) if duration is not None else None,
            can_rollback=(
                row.method != "rollback"
                and replaced
                and row.status in (DeploymentStatus.SUCCEEDED, DeploymentStatus.FAILED)
            ),
            can_cancel=cancellable,
            log=row.log if with_log else None,
        )


class DeployPlan(BaseModel):
    """What pressing "Deploy this fix" would do (the confirm dialog) and whether it can."""

    can_deploy: bool
    reason: str | None = None
    reason_code: str = "ok"  # ok | observe | no_config | no_pr | not_merged | in_progress | ...
    incident_id: str
    project: str | None = None
    service: str | None = None
    container: str | None = None
    method: str = "none"
    repo_url: str | None = None
    commit: str | None = None  # merge commit, or the branch when GitHub/GitLab did not tell us
    branch: str | None = None
    context: str | None = None
    dockerfile: str | None = None
    image: str | None = None  # tag that will be built / pulled
    image_before: str | None = None
    webhook_host: str | None = None
    auto_rollback: bool = True
    health_timeout_seconds: int = 90
    downtime_note: str | None = None
    active_deployment_id: str | None = None
    latest_deployment_id: str | None = None


# ----------------------------------------------------------------------------- the runner


STEP_TITLES = {
    "preflight": "Check the merge and the settings",
    "fetch": "Fetch the merged source",
    "build": "Build the image",
    "replace": "Replace the container",
    "health": "Health check",
    "verify": "Verify the incident",
}


@dataclass
class _Live:
    dep: Deployment
    lines: list[str] = field(default_factory=list)
    size: int = 0
    truncated: bool = False
    cancel: bool = False
    dirty: bool = False
    past_point_of_no_return: bool = False


def _steps_for(method: str) -> list[dict[str, Any]]:
    if method == "build":
        ids = ["preflight", "fetch", "build", "replace", "health", "verify"]
    elif method == "rollback":
        ids = ["preflight", "replace", "health"]
    else:  # pull | webhook
        ids = ["preflight", "build", "replace", "health", "verify"]
    titles = dict(STEP_TITLES)
    if method == "pull":
        titles["build"] = "Pull the image"
    if method == "webhook":
        titles["build"] = "Call the deploy webhook"
        titles["replace"] = "Wait for the new container"
    if method == "rollback":
        titles["replace"] = "Restore the previous image"
    return [
        {"id": i, "title": titles[i], "status": "pending", "started_at": None, "finished_at": None}
        for i in ids
    ]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_.-]+", "-", text.lower()).strip("-") or "x"


def _host(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return urlsplit(url).netloc or None
    except ValueError:
        return None


class DeploymentRunner:
    def __init__(self, services: Services):
        self.svc = services
        self._live: dict[str, _Live] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._active: dict[tuple[str, str], str] = {}

    # ---- helpers ----

    @property
    def ctx(self) -> Any:
        assert self.svc.ctx is not None
        return self.svc.ctx

    def _profile_service(
        self, project: str | None, service: str | None
    ) -> tuple[ProjectProfile | None, Service | None]:
        profile = self.ctx.profile(project)
        svc = profile.services.get(service or "") if profile and service else None
        return profile, svc

    async def _load(self, deployment_id: str) -> Deployment | None:
        live = self._live.get(deployment_id)
        if live is not None:
            return live.dep
        async with self.svc.db.session() as session:
            return await session.get(Deployment, deployment_id)

    async def _save(self, live: _Live) -> None:
        live.dep.log = "\n".join(live.lines)
        async with self.svc.db.session() as session:
            await session.merge(live.dep)
            await session.commit()
        live.dirty = False

    def _publish(self, live: _Live) -> None:
        self.svc.bus.publish(
            "deployment.updated",
            DeploymentOut.of(live.dep, cancellable=self._cancellable(live)).model_dump(mode="json"),
        )

    def _cancellable(self, live: _Live) -> bool:
        return live.dep.status == DeploymentStatus.RUNNING and not live.past_point_of_no_return

    def _log(self, live: _Live, line: str) -> None:
        """Append one (redacted, capped) line to the log and stream it. Thread-safe only when
        called from the event loop (the Docker tool hops back to it)."""
        text = redact(str(line).rstrip("\n")).text[:MAX_LINE]
        if live.truncated:
            return
        live.size += len(text) + 1
        if live.size > MAX_LOG_BYTES:
            live.truncated = True
            text = "[log truncated at 2 MB]"
        live.lines.append(text)
        live.dirty = True
        self.svc.bus.publish("deployment.log", {"id": live.dep.id, "line": text})

    async def _set_step(self, live: _Live, step_id: str, status: str) -> None:
        for step in live.dep.steps:
            if step["id"] == step_id:
                step["status"] = status
                stamp = now().isoformat()
                if status == "running":
                    step["started_at"] = stamp
                elif status in ("done", "failed", "warning", "skipped"):
                    step["finished_at"] = stamp
        live.dep.steps = [dict(s) for s in live.dep.steps]  # reassign: JSON column change tracking
        await self._save(live)
        self._publish(live)

    # ---- planning ----

    def _default_tag(self, project: str, service: str, cfg: Deploy, image: str | None) -> str:
        if cfg.image:
            return cfg.image
        if image and not image.startswith("sha256:"):
            return image
        return f"autoops/{_slug(project)}-{_slug(service)}:latest"

    async def plan(self, incident_id: str) -> DeployPlan:
        inc = await self.ctx.get_incident(incident_id)
        if inc is None:
            raise LookupError(incident_id)
        labels = inc.labels or {}
        plan = DeployPlan(can_deploy=False, incident_id=incident_id, project=inc.project)
        profile, svc = self._profile_service(inc.project, inc.service)
        plan.service = inc.service
        latest = await self._latest_for(incident_id)
        plan.latest_deployment_id = latest

        def refuse(code: str, reason: str) -> DeployPlan:
            plan.reason_code, plan.reason = code, reason
            return plan

        if profile is None or svc is None:
            return refuse("no_service", "This incident is not tied to a known project service.")
        plan.container = svc.container
        cfg = svc.deploy or Deploy()
        plan.method = cfg.method
        plan.auto_rollback = cfg.auto_rollback
        plan.health_timeout_seconds = cfg.health_timeout_seconds
        repo = profile.repository
        plan.repo_url = repo.url if repo else None
        plan.branch = repo.default_branch if repo else None
        plan.commit = labels.get("pr_merge_sha") or plan.branch
        plan.context, plan.dockerfile = cfg.context, cfg.dockerfile
        plan.webhook_host = _host(cfg.webhook_url)
        info = await self.svc.docker.container_info(svc.container) if self.svc.docker else None
        plan.image_before = info.image if info else None
        if cfg.method in ("build", "pull"):
            plan.image = (
                cfg.image
                if cfg.method == "pull" and cfg.image
                else self._default_tag(profile.project, inc.service or "", cfg, plan.image_before)
            )
        plan.downtime_note = (
            "The container is stopped and recreated: expect a short interruption of "
            f"`{svc.container}`."
            if cfg.method != "webhook"
            else "Your deploy hook decides how the container is replaced."
        )
        active = self._active.get((profile.project, inc.service or ""))
        plan.active_deployment_id = active
        if not labels.get("pull_request"):
            return refuse("no_pr", "This incident has no fix pull request.")
        if repo is None:
            return refuse("no_repo", "This project has no repository configured.")
        if inc.status == "resolved":
            return refuse("resolved", "This incident is already resolved.")
        if labels.get("pr_state") != "merged":
            return refuse(
                "not_merged", "The pull request is not merged yet. Merge it first (or press check)."
            )
        if policy.effective_mode(profile, self.ctx.settings) == Mode.OBSERVE:
            return refuse(
                "observe",
                "Observe mode never acts. Switch this project (or the global mode) to Approval "
                "or Autonomous to deploy from here.",
            )
        if cfg.method == "none":
            return refuse(
                "no_config",
                f"No deploy method is configured for `{inc.service}`. Choose one in Projects → "
                f"{profile.project} → {inc.service} → Deploy, or deploy it yourself and press "
                "“I deployed it”.",
            )
        if cfg.method == "webhook" and not cfg.webhook_url:
            return refuse("no_config", "The deploy webhook URL is empty (Projects → Deploy).")
        if cfg.method == "pull" and not plan.image:
            return refuse("no_config", "Set the image to pull (Projects → Deploy).")
        if self.svc.docker is None:
            return refuse("no_docker", "Docker is not available to AutoOps.")
        if active:
            return refuse("in_progress", "A deployment of this service is already running.")
        plan.can_deploy, plan.reason, plan.reason_code = True, None, "ok"
        return plan

    async def _latest_for(self, incident_id: str) -> str | None:
        async with self.svc.db.session() as session:
            stmt = (
                select(Deployment.id)
                .where(Deployment.incident_id == incident_id)
                .order_by(Deployment.created_at.desc())
                .limit(1)
            )
            return (await session.execute(stmt)).scalar_one_or_none()

    # ---- start / rollback / cancel ----

    async def start(self, incident_id: str, started_by: str = "user") -> DeploymentOut:
        inc = await self.ctx.get_incident(incident_id)
        if inc is None:
            raise DeployRefused("incident not found", 404, "not_found")
        plan = await self.plan(incident_id)
        if plan.reason_code == "not_merged":
            # the watcher polls once a minute: look now before saying no
            watcher = self.svc.pr_watcher
            if watcher is not None:
                with contextlib.suppress(Exception):
                    await watcher.check(incident_id)
                plan = await self.plan(incident_id)
                inc = await self.ctx.get_incident(incident_id) or inc
        if not plan.can_deploy:
            raise DeployRefused(plan.reason or "cannot deploy", 409, plan.reason_code)
        profile, svc = self._profile_service(inc.project, inc.service)
        assert profile is not None and svc is not None and svc.deploy is not None
        cfg, repo = svc.deploy, profile.repository
        assert repo is not None
        # Trust the Git host, not a label: the PR must really be merged.
        merge_sha = (inc.labels or {}).get("pr_merge_sha")
        parsed = parse_pr_url((inc.labels or {}).get("pull_request", ""))
        if cfg.method in ("build", "webhook", "pull") and parsed is not None:
            client, reason = client_for(self.ctx.git, profile)
            if client is not None:
                try:
                    pr = await client.pull_request(parsed[0], parsed[1])
                except GitError as exc:
                    raise DeployRefused(f"{client.label} refused the request: {exc}") from exc
                if pr is not None:
                    if not pr.get("merged"):
                        raise DeployRefused(
                            "The Git host says this pull request is not merged.", 409, "not_merged"
                        )
                    merge_sha = pr.get("merge_commit_sha") or merge_sha
            elif cfg.method == "build":
                raise DeployRefused(f"Cannot fetch the source: {reason}", 409, "no_token")
        commit = merge_sha or repo.default_branch
        dep = Deployment(
            incident_id=incident_id,
            project=profile.project,
            service=inc.service or "",
            container=svc.container,
            method=cfg.method,
            status=DeploymentStatus.QUEUED,
            steps=_steps_for(cfg.method),
            repo_url=repo.url,
            commit_sha=commit,
            image_before=None,
            auto_rollback=cfg.auto_rollback,
            started_by=started_by,
        )
        return await self._launch(dep, profile, svc, cfg)

    async def rollback(self, deployment_id: str, started_by: str = "user") -> DeploymentOut:
        parent = await self._load(deployment_id)
        if parent is None:
            raise DeployRefused("deployment not found", 404, "not_found")
        parent_out = DeploymentOut.of(parent)
        if not parent_out.can_rollback or not parent.image_before:
            raise DeployRefused(
                "Nothing to roll back: this deployment did not replace the container.", 409
            )
        profile, svc = self._profile_service(parent.project, parent.service)
        if profile is None or svc is None:
            raise DeployRefused("the project or service no longer exists", 409)
        if policy.effective_mode(profile, self.ctx.settings) == Mode.OBSERVE:
            raise DeployRefused("Observe mode never acts.", 409, "observe")
        dep = Deployment(
            incident_id=parent.incident_id,
            project=parent.project,
            service=parent.service,
            container=svc.container,
            method="rollback",
            status=DeploymentStatus.QUEUED,
            steps=_steps_for("rollback"),
            repo_url=parent.repo_url,
            commit_sha=parent.commit_sha,
            image_before=parent.image_after,
            image_after=parent.image_before,
            auto_rollback=False,
            rollback_of=parent.id,
            started_by=started_by,
        )
        return await self._launch(dep, profile, svc, svc.deploy or Deploy())

    async def cancel(self, deployment_id: str) -> DeploymentOut:
        live = self._live.get(deployment_id)
        if live is None:
            row = await self._load(deployment_id)
            if row is None:
                raise DeployRefused("deployment not found", 404, "not_found")
            raise DeployRefused(f"This deployment is already {row.status}.", 409)
        if not self._cancellable(live):
            raise DeployRefused(
                "Too late to cancel: the container is already being replaced. Use rollback "
                "if the result is wrong.",
                409,
            )
        live.cancel = True
        self._log(live, "Cancel requested: stopping before the container is replaced.")
        return DeploymentOut.of(live.dep, cancellable=True)

    async def _launch(
        self, dep: Deployment, profile: ProjectProfile, svc: Service, cfg: Deploy
    ) -> DeploymentOut:
        key = (dep.project, dep.service)
        if key in self._active:
            raise DeployRefused(
                "A deployment of this service is already running.", 409, "in_progress"
            )
        async with self.svc.db.session() as session:
            session.add(dep)
            await session.commit()
        live = _Live(dep)
        self._live[dep.id] = live
        self._active[key] = dep.id
        await audit(
            self.svc.db,
            "user",
            "deploy_start" if dep.method != "rollback" else "rollback_start",
            f"{dep.project}/{dep.service}",
            f"{dep.method} {dep.commit_sha or ''} by {dep.started_by}".strip(),
            dep.incident_id,
        )
        self._publish(live)
        task = asyncio.create_task(self._run(live, profile, svc, cfg), name=f"deploy-{dep.id[:8]}")
        self._tasks[dep.id] = task
        return DeploymentOut.of(dep, cancellable=False)

    async def wait(self, deployment_id: str, timeout: float = 30) -> None:
        """Tests: wait for a running deployment to finish."""
        task = self._tasks.get(deployment_id)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), timeout)

    async def get(self, deployment_id: str) -> DeploymentOut | None:
        live = self._live.get(deployment_id)
        row = live.dep if live else await self._load(deployment_id)
        if row is None:
            return None
        if live is not None:
            row.log = "\n".join(live.lines)
        return DeploymentOut.of(
            row, with_log=True, cancellable=bool(live and self._cancellable(live))
        )

    async def list(
        self, incident_id: str | None = None, project: str | None = None, limit: int = 50
    ) -> list[DeploymentOut]:
        async with self.svc.db.session() as session:
            stmt = select(Deployment).order_by(Deployment.created_at.desc()).limit(limit)
            if incident_id:
                stmt = stmt.where(Deployment.incident_id == incident_id)
            if project:
                stmt = stmt.where(Deployment.project == project)
            rows = list((await session.execute(stmt)).scalars())
        out = []
        for row in rows:
            live = self._live.get(row.id)
            out.append(
                DeploymentOut.of(
                    live.dep if live else row,
                    cancellable=bool(live and self._cancellable(live)),
                )
            )
        return out

    async def recover(self) -> None:
        """A deployment that was running when AutoOps stopped cannot be resumed: say so."""
        async with self.svc.db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(Deployment).where(Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES))
                    )
                ).scalars()
            )
            for row in rows:
                row.status = DeploymentStatus.FAILED
                row.finished_at = now()
                row.error = (
                    "AutoOps restarted while this deployment was running. Check the service: it "
                    "may be running the old or the new version."
                )
                row.steps = [
                    {**s, "status": "failed"} if s.get("status") == "running" else s
                    for s in (row.steps or [])
                ]
            await session.commit()

    async def stop(self) -> None:
        for task in self._tasks.values():
            task.cancel()

    # ---- the run ----

    async def _run(self, live: _Live, profile: ProjectProfile, svc: Service, cfg: Deploy) -> None:
        dep = live.dep
        flusher = asyncio.create_task(self._flush_loop(live))
        dep.status = DeploymentStatus.RUNNING
        dep.started_at = now()
        await self._save(live)
        self._publish(live)
        current = "preflight"
        try:
            if dep.method == "rollback":
                await self._run_rollback(live, svc)
            else:
                current = await self._run_deploy(live, profile, svc, cfg)
            if dep.status == DeploymentStatus.RUNNING:
                dep.status = DeploymentStatus.SUCCEEDED
        except _Cancelled:
            dep.status = DeploymentStatus.CANCELLED
            dep.error = (
                "Cancelled before the container was replaced; the running service was not touched."
            )
            self._log(live, dep.error)
            await self._mark_running_step(live, "failed")
        except _Failed as exc:
            dep.status = DeploymentStatus.FAILED
            dep.error = str(exc)
            self._log(live, f"FAILED: {exc}")
            await self._mark_running_step(live, "failed")
        except asyncio.CancelledError:
            dep.status = DeploymentStatus.FAILED
            dep.error = "AutoOps is shutting down; the deployment was interrupted."
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("deployment %s crashed in step %s", dep.id, current)
            dep.status = DeploymentStatus.FAILED
            dep.error = f"unexpected error: {exc.__class__.__name__}: {exc}"
            self._log(live, f"FAILED: {dep.error}")
            await self._mark_running_step(live, "failed")
        finally:
            flusher.cancel()
            dep.finished_at = now()
            # Whatever happened, the next deploy of this service must be possible.
            self._active.pop((dep.project, dep.service), None)
            try:
                await self._finish(live)
            finally:
                self._live.pop(dep.id, None)
                self._tasks.pop(dep.id, None)

    async def _flush_loop(self, live: _Live) -> None:
        while True:
            await asyncio.sleep(1.0)
            if live.dirty:
                await self._save(live)

    async def _mark_running_step(self, live: _Live, status: str) -> None:
        for step in live.dep.steps:
            if step["status"] == "running":
                await self._set_step(live, step["id"], status)

    async def _finish(self, live: _Live) -> None:
        dep = live.dep
        await self._save(live)
        self._publish(live)
        await audit(
            self.svc.db,
            "autoops",
            f"deploy_{dep.status}",
            f"{dep.project}/{dep.service}",
            (dep.error or f"{dep.method} ok")[:300],
            dep.incident_id,
        )
        if dep.incident_id:
            await self._note_on_incident(live)

    async def _note_on_incident(self, live: _Live) -> None:
        dep = live.dep
        inc = await self.ctx.get_incident(dep.incident_id)
        if inc is None:
            return
        text = {
            DeploymentStatus.SUCCEEDED: (
                "Deployed from the dashboard and the service is healthy"
                + (
                    "; the incident is resolved."
                    if dep.incident_resolved
                    else ". The incident resolves once its alert is quiet."
                )
            ),
            DeploymentStatus.ROLLED_BACK: f"The deployment failed and was rolled back: {dep.error}",
            DeploymentStatus.FAILED: f"The deployment failed: {dep.error}",
            DeploymentStatus.CANCELLED: "The deployment was cancelled; nothing was changed.",
        }.get(DeploymentStatus(dep.status))
        if not text:
            return
        title = "Rollback" if dep.method == "rollback" else "Deploy the merged fix"
        try:
            async with self.ctx.step(inc.id, inc.run_count or 1, "executor", title) as step:
                step.summary = (
                    f"{text}\nDeployment `{dep.id[:8]}` ({dep.method}, "
                    f"commit {(dep.commit_sha or '-')[:10]}). The deployment console has the log."
                )
        except Exception as exc:  # noqa: BLE001
            log.info("could not add the deployment note to incident %s: %s", inc.id, exc)

    # ---- steps ----

    async def _step(self, live: _Live, step_id: str, fn: Callable[[], Awaitable[Any]]) -> Any:
        await self._set_step(live, step_id, "running")
        self._log(live, f"==> {next(s['title'] for s in live.dep.steps if s['id'] == step_id)}")
        result = await fn()
        await self._set_step(live, step_id, "done")
        return result

    def _check_cancel(self, live: _Live) -> None:
        if live.cancel:
            raise _Cancelled

    async def _run_deploy(
        self, live: _Live, profile: ProjectProfile, svc: Service, cfg: Deploy
    ) -> str:
        dep, docker = live.dep, self.svc.docker
        assert docker is not None
        info = await docker.container_info(svc.container)
        if info is None:
            raise _Failed(f"container `{svc.container}` does not exist")
        dep.image_before = info.image_id or info.image
        before_ref = info.image
        before_dt = info.created_at
        tag = self._default_tag(profile.project, dep.service, cfg, before_ref)
        repo = profile.repository
        assert repo is not None

        async def preflight() -> None:
            self._log(
                live, f"Project {dep.project}, service {dep.service} (container {svc.container})"
            )
            self._log(live, f"Repository {dep.repo_url} @ {(dep.commit_sha or '')[:12]}")
            self._log(live, f"Method: {cfg.method}; image before: {before_ref or '?'}")
            self._log(
                live,
                f"Health timeout {cfg.health_timeout_seconds}s; auto-rollback "
                f"{'on' if cfg.auto_rollback else 'off'}",
            )

        await self._step(live, "preflight", preflight)
        self._check_cancel(live)

        image_ref = tag
        if cfg.method == "build":
            context = await self._step(live, "fetch", lambda: self._fetch(live, profile, cfg))
            self._check_cancel(live)

            async def build() -> str:
                self._log(
                    live, f"docker build -t {tag} -f {cfg.dockerfile} (context: {cfg.context})"
                )
                try:
                    image_id = await asyncio.wait_for(
                        docker.build_image(
                            context, tag, cfg.dockerfile, lambda ln: self._log(live, ln)
                        ),
                        BUILD_TIMEOUT_SECONDS,
                    )
                except (DockerError, TimeoutError) as exc:
                    raise _Failed(
                        f"The build failed: {exc or 'timed out'}. The running service was not "
                        "touched."
                    ) from exc
                self._log(live, f"Built {tag} ({image_id[:19]})")
                return image_id

            await self._step(live, "build", build)
        elif cfg.method == "pull":
            pull_ref = cfg.image or ""
            image_ref = pull_ref

            async def pull() -> None:
                self._log(live, f"docker pull {pull_ref}")
                try:
                    image_id = await asyncio.wait_for(
                        docker.pull_image(pull_ref, lambda ln: self._log(live, ln)),
                        BUILD_TIMEOUT_SECONDS,
                    )
                except (DockerError, TimeoutError) as exc:
                    raise _Failed(
                        f"The pull failed: {exc or 'timed out'}. The running service is untouched."
                    ) from exc
                self._log(live, f"Pulled {pull_ref} ({image_id[:19]})")

            await self._step(live, "build", pull)
        else:  # webhook
            await self._step(live, "build", lambda: self._webhook(live, profile, svc, cfg))
        self._check_cancel(live)

        # ---- replace: from here on, cancelling is no longer possible ----
        live.past_point_of_no_return = True
        self._publish(live)

        async def replace() -> None:
            self.svc.disruptions.mark(svc.container, cfg.health_timeout_seconds + 120)
            if cfg.method == "webhook":
                await self._wait_new_container(live, svc, cfg, before_dt, dep.image_before)
            else:
                self._log(live, f"Recreating {svc.container} from {image_ref}")
                try:
                    await docker.recreate(svc.container, image=image_ref)
                except Exception as exc:  # noqa: BLE001
                    raise _Failed(
                        f"Replacing the container failed: {exc}. AutoOps restores the original "
                        "container when it can: check that the service is running."
                    ) from exc
            after = await docker.container_info(svc.container)
            dep.image_after = (after.image_id or after.image) if after else None
            self._log(live, f"Now running image {dep.image_after or '?'}")

        await self._step(live, "replace", replace)

        healthy, detail = await self._step(live, "health", lambda: self._health(live, svc, cfg))
        if not healthy:
            await self._rollback_after_failure(live, svc, cfg, detail)
            return "health"

        await self._verify(live)
        return "verify"

    async def _fetch(self, live: _Live, profile: ProjectProfile, cfg: Deploy) -> bytes:
        dep = live.dep
        client, reason = client_for(self.ctx.git, profile)
        if client is None:
            raise _Failed(f"Cannot fetch the source: {reason}")
        ref = dep.commit_sha or (profile.repository.default_branch if profile.repository else "")
        self._log(live, f"Downloading {client.label} source archive at {ref[:12]} ...")
        try:
            archive = await client.archive(dep.repo_url or "", ref)
        except GitError as exc:
            raise _Failed(f"Could not download the source: {exc}") from exc
        self._log(live, f"Downloaded {len(archive) / 1024:.0f} KB")
        try:
            context = await asyncio.to_thread(build_context, archive, cfg.context)
            ok = await asyncio.to_thread(has_file, context, cfg.dockerfile)
        except ArchiveError as exc:
            raise _Failed(str(exc)) from exc
        if not ok:
            raise _Failed(
                f"`{cfg.dockerfile}` was not found in the build context `{cfg.context}` of the "
                "downloaded source (Projects → service → Deploy)."
            )
        self._log(live, f"Build context `{cfg.context}`: {len(context) / 1024:.0f} KB")
        return context

    async def _webhook(
        self, live: _Live, profile: ProjectProfile, svc: Service, cfg: Deploy
    ) -> None:
        dep = live.dep
        url = cfg.webhook_url or ""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise _Failed("The deploy webhook URL must start with http:// or https://")
        safe = f"{parts.scheme}://{parts.netloc}{parts.path}"
        headers = {"Content-Type": "application/json", "User-Agent": "autoops-deploy"}
        if cfg.webhook_token:
            headers["Authorization"] = f"Bearer {cfg.webhook_token}"
        body = {
            "source": "autoops",
            "project": dep.project,
            "service": dep.service,
            "container": svc.container,
            "repository": dep.repo_url,
            "commit": dep.commit_sha,
            "incident_id": dep.incident_id,
            "deployment_id": dep.id,
        }
        self._log(live, f"POST {safe}")
        try:
            r = await self.svc.http.post(url, json=body, headers=headers, timeout=30)
        except Exception as exc:  # noqa: BLE001
            raise _Failed(
                f"The deploy webhook is unreachable: {exc.__class__.__name__}: {exc}"
            ) from exc
        self._log(live, f"-> HTTP {r.status_code} {r.text[:200]}")
        if r.status_code >= 300:
            raise _Failed(f"The deploy webhook answered HTTP {r.status_code}.")

    async def _wait_new_container(
        self,
        live: _Live,
        svc: Service,
        cfg: Deploy,
        before_created: datetime | None,
        before_image: str | None,
    ) -> None:
        docker = self.svc.docker
        assert docker is not None
        deadline = time.monotonic() + cfg.health_timeout_seconds
        poll = max(0.05, self.svc.env.verification_poll_seconds)
        while time.monotonic() < deadline:
            info = await docker.container_info(svc.container)
            if info is not None:
                newer = bool(
                    before_created and info.created_at and info.created_at > before_created
                )
                changed = bool(before_image and info.image_id and info.image_id != before_image)
                if newer or changed:
                    self._log(live, "A new container is running.")
                    return
            await asyncio.sleep(poll)
        raise _Failed(
            "The webhook was accepted but no new container appeared within "
            f"{cfg.health_timeout_seconds}s. Check your deploy pipeline."
        )

    async def _health(self, live: _Live, svc: Service, cfg: Deploy) -> tuple[bool, str]:
        env = self.svc.env
        await asyncio.sleep(env.verification_settle_seconds)
        deadline = time.monotonic() + cfg.health_timeout_seconds
        detail = "no health result"
        attempt = 0
        while True:
            attempt += 1
            result = await self.svc.prober.probe_service(self.svc.docker, svc)
            detail = result.detail
            self._log(live, f"health check #{attempt}: {'ok' if result.ok else 'NOT ok'}: {detail}")
            if result.ok:
                return True, detail
            if time.monotonic() >= deadline:
                return False, detail
            await asyncio.sleep(max(0.05, env.verification_poll_seconds))

    async def _rollback_after_failure(
        self, live: _Live, svc: Service, cfg: Deploy, detail: str
    ) -> None:
        dep, docker = live.dep, self.svc.docker
        assert docker is not None
        await self._set_step(live, "health", "failed")
        reason = f"The new version is not healthy after {cfg.health_timeout_seconds}s: {detail}."
        if not (cfg.auto_rollback and dep.image_before):
            dep.status = DeploymentStatus.FAILED
            dep.error = reason + " Auto-rollback is off: roll back from this page if needed."
            self._log(live, dep.error)
            self._mark_verify_skipped(live)
            return
        self._log(live, reason)
        self._log(live, f"Rolling back to the previous image {dep.image_before[:19]} ...")
        try:
            self.svc.disruptions.mark(svc.container, 180)
            await docker.recreate(svc.container, image=dep.image_before)
        except Exception as exc:  # noqa: BLE001
            dep.status = DeploymentStatus.FAILED
            dep.error = f"{reason} The automatic rollback also failed: {exc}. Fix it by hand."
            self._log(live, dep.error)
            self._mark_verify_skipped(live)
            return
        restored = await self.svc.prober.probe_service(docker, svc)
        dep.status = DeploymentStatus.ROLLED_BACK
        dep.error = (
            f"{reason} Rolled back to the previous version, which is "
            f"{'healthy again' if restored.ok else 'NOT healthy either: ' + restored.detail}."
        )
        self._log(live, dep.error)
        self._mark_verify_skipped(live)

    def _mark_verify_skipped(self, live: _Live) -> None:
        for step in live.dep.steps:
            if step["id"] == "verify" and step["status"] == "pending":
                step["status"] = "skipped"

    async def _verify(self, live: _Live) -> None:
        dep = live.dep
        watcher = self.svc.pr_watcher

        async def verify() -> None:
            if watcher is None or not dep.incident_id:
                self._log(live, "No incident to verify.")
                return
            timeout = self.ctx.settings.verification_timeout_seconds
            deadline = time.monotonic() + timeout
            detail = ""
            while True:
                try:
                    res = await watcher.check(dep.incident_id, deployed=True)
                except Exception as exc:  # noqa: BLE001
                    detail = f"verification error: {exc}"
                    res = None
                if res is not None:
                    detail = res.detail
                    self._log(live, f"incident check: {res.state}: {detail}")
                    if res.resolved:
                        dep.incident_resolved = True
                        self._log(
                            live,
                            "The incident is resolved: healthy service, quiet alert.",
                        )
                        return
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(max(0.05, self.svc.env.verification_poll_seconds))
            self._log(
                live,
                "The service is healthy, but the incident is not resolved yet: "
                f"{detail}. AutoOps keeps checking and resolves it when the alert is quiet.",
            )

        await self._set_step(live, "verify", "running")
        self._log(live, f"==> {STEP_TITLES['verify']}")
        await verify()
        await self._set_step(live, "verify", "done" if dep.incident_resolved else "warning")

    async def _run_rollback(self, live: _Live, svc: Service) -> None:
        dep, docker = live.dep, self.svc.docker
        assert docker is not None
        cfg = svc.deploy or Deploy()
        target = dep.image_after
        if not target:
            raise _Failed("There is no previous image to restore.")
        await self._step(
            live,
            "preflight",
            lambda: self._say(
                live,
                f"Restore {svc.container} to {target[:19]} (was {(dep.image_before or '?')[:19]})",
            ),
        )

        async def replace() -> None:
            self.svc.disruptions.mark(svc.container, cfg.health_timeout_seconds + 120)
            live.past_point_of_no_return = True
            try:
                await docker.recreate(svc.container, image=target)
            except Exception as exc:  # noqa: BLE001
                raise _Failed(f"Restoring the previous image failed: {exc}") from exc

        await self._step(live, "replace", replace)
        healthy, detail = await self._step(live, "health", lambda: self._health(live, svc, cfg))
        if not healthy:
            raise _Failed(f"The restored version is not healthy: {detail}")

    async def _say(self, live: _Live, text: str) -> None:
        self._log(live, text)
