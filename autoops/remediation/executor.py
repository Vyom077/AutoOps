"""Executes catalog actions against Docker (and GitHub / GitLab for pull and merge requests)."""

from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from autoops.profiles import ProjectProfile
from autoops.remediation.catalog import with_defaults
from autoops.tools.datastores import mongo_cmd, mysql_cmd
from autoops.tools.docker import DockerAPI, ExpectedDisruptions
from autoops.tools.git import GitClient, GitError

log = logging.getLogger(__name__)


@dataclass
class ExecResult:
    ok: bool
    message: str
    rollback: dict[str, Any] | None = None
    details: dict[str, Any] = field(default_factory=dict)


def describe(action: str, target: str, params: dict[str, Any], profile: ProjectProfile) -> str:
    """Human-readable dry run of what the action will do."""
    container = profile.services[target].container if target in profile.services else target
    p = with_defaults(action, params)
    match action:
        case "restart_container":
            return f"docker restart {container} (10 s graceful stop timeout)"
        case "start_container":
            return f"docker start {container}"
        case "stop_container":
            return f"docker stop {container} — {target} will be offline until started again"
        case "flush_redis_keys":
            if p["pattern"] in ("*", ""):
                return f"redis-cli FLUSHALL inside {container} — deletes ALL keys"
            return f"redis-cli --scan --pattern {p['pattern']!r} | DEL inside {container}"
        case "kill_idle_pg_connections":
            return (
                f"pg_terminate_backend() on connections idle > {p['idle_seconds']} s "
                f"inside {container}"
            )
        case "kill_idle_mysql_connections":
            return (
                f"KILL <id> for MySQL connections idle > {p['idle_seconds']} s inside {container}"
            )
        case "kill_slow_mongo_operations":
            return (
                f"db.killOp() on MongoDB operations running > {p['seconds']} s inside {container}"
            )
        case "scale_service":
            return f"run {p.get('replicas')} replica(s) of {container} (clones without ports)"
        case "rollback_image":
            return f"recreate {container} from image {p.get('image')} (same config)"
        case "open_pull_request":
            files = [f.get("path") for f in p.get("files") or []]
            return (
                f"open a pull request '{p.get('title')}' on branch {p.get('branch')} "
                f"changing {', '.join(files) or 'no files'}"
            )
        case "noop_escalate":
            return f"no automatic change; escalate to a human: {p.get('message', '')}"
    return f"{action} on {container}"


class Executor:
    def __init__(
        self,
        docker: DockerAPI | None,
        disruptions: ExpectedDisruptions,
        git: Callable[[ProjectProfile], GitClient | None] | None = None,
    ):
        self.docker = docker
        self.disruptions = disruptions
        self.git = git

    async def execute(
        self, action: str, target: str, params: dict[str, Any], profile: ProjectProfile
    ) -> ExecResult:
        p = with_defaults(action, params)
        if action == "noop_escalate":
            return ExecResult(True, f"escalated: {p.get('message', '')}")
        if action == "open_pull_request":
            return await self._open_pr(p, profile)
        if self.docker is None:
            return ExecResult(False, "Docker is not available")
        svc = profile.services.get(target)
        if svc is None:
            return ExecResult(False, f"unknown service {target}")
        container = svc.container
        try:
            match action:
                case "restart_container":
                    self.disruptions.mark(container)
                    await self.docker.restart(container)
                    return ExecResult(True, f"restarted {container}")
                case "start_container":
                    self.disruptions.mark(container)
                    await self.docker.start(container)
                    return ExecResult(True, f"started {container}")
                case "stop_container":
                    self.disruptions.mark(container, 3600)
                    await self.docker.stop(container)
                    return ExecResult(True, f"stopped {container}")
                case "flush_redis_keys":
                    return await self._flush_redis(container, str(p.get("pattern") or "*"))
                case "kill_idle_pg_connections":
                    return await self._kill_idle_pg(container, float(p["idle_seconds"]))
                case "kill_idle_mysql_connections":
                    return await self._kill_idle_mysql(container, float(p["idle_seconds"]))
                case "kill_slow_mongo_operations":
                    return await self._kill_slow_mongo(container, float(p["seconds"]))
                case "scale_service":
                    names = await self.docker.scale(container, int(p["replicas"]))
                    return ExecResult(
                        True, f"{len(names)} replica(s) running: {', '.join(names) or '-'}"
                    )
                case "rollback_image":
                    image = str(p.get("image") or "")
                    if not image:
                        return ExecResult(False, "rollback_image needs an `image` param")
                    info = await self.docker.container_info(container)
                    previous = info.image if info else None
                    self.disruptions.mark(container)
                    await self.docker.recreate(container, image=image)
                    return ExecResult(
                        True,
                        f"recreated {container} from {image} (was {previous})",
                        rollback={"image": previous} if previous else None,
                    )
        except Exception as exc:  # noqa: BLE001
            log.exception("action %s on %s failed", action, container)
            return ExecResult(False, f"{action} failed: {exc.__class__.__name__}: {exc}")
        return ExecResult(False, f"unsupported action {action}")

    async def rollback(
        self, action: str, target: str, info: dict[str, Any], profile: ProjectProfile
    ) -> ExecResult:
        if self.docker is None or target not in profile.services:
            return ExecResult(False, "cannot roll back")
        container = profile.services[target].container
        try:
            if action == "rollback_image" and info.get("image"):
                self.disruptions.mark(container)
                await self.docker.recreate(container, image=info["image"])
                return ExecResult(True, f"restored {container} to {info['image']}")
        except Exception as exc:  # noqa: BLE001
            return ExecResult(False, f"rollback failed: {exc}")
        return ExecResult(False, "nothing to roll back")

    async def _flush_redis(self, container: str, pattern: str) -> ExecResult:
        assert self.docker is not None
        _, before = await self.docker.exec(container, ["redis-cli", "DBSIZE"])
        if pattern in ("*", ""):
            code, out = await self.docker.exec(container, ["redis-cli", "FLUSHALL"])
        else:
            script = (
                f"redis-cli --scan --pattern {shlex.quote(pattern)} | xargs -r -n 500 redis-cli DEL"
            )
            code, out = await self.docker.exec(container, ["sh", "-c", script])
        _, after = await self.docker.exec(container, ["redis-cli", "DBSIZE"])
        if code != 0 or "ERR" in out:
            return ExecResult(False, f"redis flush failed (exit {code}): {out.strip()[:300]}")
        return ExecResult(
            True,
            f"flushed keys matching {pattern!r}: {before.strip() or '?'} -> "
            f"{after.strip() or '?'} keys",
        )

    async def _kill_idle_pg(self, container: str, idle_seconds: float) -> ExecResult:
        assert self.docker is not None
        info = await self.docker.container_info(container)
        env = info.env if info else {}
        user = env.get("POSTGRES_USER", "postgres")
        dbname = env.get("POSTGRES_DB", user)
        sql = (
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            "WHERE state IN ('idle', 'idle in transaction', 'idle in transaction (aborted)') "
            f"AND state_change < now() - interval '{int(idle_seconds)} seconds' "
            "AND pid <> pg_backend_pid()"
        )
        code, out = await self.docker.exec(
            container, ["psql", "-U", user, "-d", dbname, "-tAc", sql]
        )
        if code != 0:
            return ExecResult(False, f"psql failed (exit {code}): {out.strip()[:300]}")
        m = re.search(r"\d+", out)
        killed = int(m.group()) if m else 0
        return ExecResult(
            True, f"terminated {killed} idle connection(s) (idle > {int(idle_seconds)} s)"
        )

    async def _kill_idle_mysql(self, container: str, idle_seconds: float) -> ExecResult:
        assert self.docker is not None
        secs = int(idle_seconds)
        select = (
            "SELECT ID FROM information_schema.PROCESSLIST WHERE COMMAND = 'Sleep' "
            f"AND TIME > {secs} AND ID <> CONNECTION_ID() "
            "AND USER NOT IN ('system user', 'event_scheduler')"
        )
        code, out = await self.docker.exec(container, mysql_cmd(select))
        if code != 0:
            return ExecResult(False, f"mysql failed (exit {code}): {out.strip()[:300]}")
        ids = [ln.strip() for ln in out.splitlines() if ln.strip().isdigit()]
        killed = 0
        for pid in ids:
            code, _ = await self.docker.exec(container, mysql_cmd(f"KILL {int(pid)}"))
            killed += code == 0
        return ExecResult(True, f"terminated {killed} idle connection(s) (idle > {secs} s)")

    async def _kill_slow_mongo(self, container: str, seconds: float) -> ExecResult:
        assert self.docker is not None
        js = (
            "var n = 0; "
            f"db.currentOp({{active: true, secs_running: {{$gt: {int(seconds)}}}}}).inprog"
            ".filter(function (o) { return o.ns && !/^(admin|local|config)\\./.test(o.ns); })"
            ".forEach(function (o) { db.killOp(o.opid); n++; }); print('killed=' + n)"
        )
        code, out = await self.docker.exec(container, mongo_cmd(js))
        if code != 0:
            return ExecResult(False, f"mongosh failed (exit {code}): {out.strip()[:300]}")
        m = re.search(r"killed=(\d+)", out)
        killed = int(m.group(1)) if m else 0
        return ExecResult(True, f"killed {killed} operation(s) running > {int(seconds)} s")

    async def _open_pr(self, p: dict[str, Any], profile: ProjectProfile) -> ExecResult:
        if profile.repository is None:
            return ExecResult(False, "project has no repository configured")
        try:
            client = self.git(profile) if self.git else None
        except GitError as exc:
            return ExecResult(False, str(exc))
        if client is None:
            return ExecResult(False, "no Git host token configured for this repository")
        files = p.get("files") or []
        if isinstance(files, dict):
            files = [{"path": k, "content": v} for k, v in files.items()]
        try:
            pr = await client.open_pull_request(
                profile.repository.url,
                profile.repository.default_branch,
                str(p["branch"]),
                str(p["title"]),
                str(p.get("body") or ""),
                files,
            )
        except Exception as exc:  # noqa: BLE001
            return ExecResult(False, f"opening the pull request failed: {exc}")
        return ExecResult(
            True, f"opened pull request #{pr.number}: {pr.url}", details={"url": pr.url}
        )
