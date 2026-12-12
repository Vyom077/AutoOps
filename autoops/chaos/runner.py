"""Chaos lab: load ``chaos/scenarios/*.yaml`` and run their steps via Docker + httpx."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import BaseModel, Field
from sqlalchemy import select

from autoops.audit import audit
from autoops.db import ChaosRun, Database, now
from autoops.projects_store import ProjectStore
from autoops.tools.docker import DockerAPI

log = logging.getLogger(__name__)

STEP_TYPES = {
    "exec",
    "stop_container",
    "kill_container",
    "start_container",
    "restart_container",
    "http_load",
    "sleep",
    "set_env_and_recreate",
}


class Scenario(BaseModel):
    name: str
    title: str = ""
    description: str = ""
    project: str | None = None
    expected_alerts: list[str] = Field(default_factory=list)
    expected_fix: str | None = None
    inject: list[dict[str, Any]] = Field(default_factory=list)
    recover: list[dict[str, Any]] = Field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title or self.name,
            "description": self.description,
            "project": self.project,
            "expected_alerts": self.expected_alerts,
            "expected_fix": self.expected_fix,
        }


class ChaosError(RuntimeError):
    pass


class ChaosRunner:
    def __init__(
        self,
        scenarios_dir: Path,
        docker: DockerAPI | None,
        projects: ProjectStore,
        db: Database,
        http: httpx.AsyncClient | None = None,
    ):
        self.dir = scenarios_dir
        self.docker = docker
        self.projects = projects
        self.db = db
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient(timeout=5)
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    async def aclose(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        if self._owns_http:
            await self._http.aclose()

    def _resolve_project(self, project: str | None) -> str | None:
        """A scenario names the project it was written for (the demo shop's Compose project,
        `demo-target`). The profile watching that Compose project may have been given another name
        (`demo-e-commerce`): use it, so scenarios work whatever the user called the project."""
        if not project or self.projects.get(project) is not None:
            return project
        for profile in self.projects.registry.profiles.values():
            if profile.compose_project == project:
                return profile.project
        return project

    def scenarios(self) -> list[Scenario]:
        out: list[Scenario] = []
        if not self.dir.is_dir():
            return out
        for file in sorted([*self.dir.glob("*.yaml"), *self.dir.glob("*.yml")]):
            try:
                data = yaml.safe_load(file.read_text()) or {}
                data.setdefault("name", file.stem)
                scenario = Scenario.model_validate(data)
                scenario.project = self._resolve_project(scenario.project)
                out.append(scenario)
            except Exception as exc:  # noqa: BLE001
                log.error("invalid chaos scenario %s: %s", file, exc)
        return out

    def get(self, name: str) -> Scenario | None:
        return next((s for s in self.scenarios() if s.name == name), None)

    def _container(self, scenario: Scenario, step: dict[str, Any]) -> str:
        if step.get("container"):
            return str(step["container"])
        service = str(step.get("service") or "")
        if not service:
            raise ChaosError(f"step {step.get('type')} needs `service` or `container`")
        profile = self.projects.get(scenario.project) if scenario.project else None
        if profile is not None and service in profile.services:
            return profile.services[service].container
        return f"{scenario.project}-{service}" if scenario.project else service

    async def _step(self, scenario: Scenario, step: dict[str, Any]) -> str:
        kind = step.get("type")
        if kind not in STEP_TYPES:
            raise ChaosError(f"unknown step type {kind!r}")
        if kind == "sleep":
            await asyncio.sleep(float(step.get("seconds", 1)))
            return f"slept {step.get('seconds', 1)} s"
        if kind == "http_load":
            return await self._http_load(step)
        if self.docker is None:
            raise ChaosError("Docker is not available")
        container = self._container(scenario, step)
        match kind:
            case "exec":
                code, out = await self.docker.exec(container, step.get("cmd") or [])
                return f"exec in {container} -> exit {code}: {out.strip()[-300:]}"
            case "stop_container":
                await self.docker.stop(container)
            case "kill_container":
                await self.docker.kill(container, str(step.get("signal", "SIGKILL")))
            case "start_container":
                await self.docker.start(container)
            case "restart_container":
                await self.docker.restart(container)
            case "set_env_and_recreate":
                env = {str(k): str(v) for k, v in (step.get("env") or {}).items()}
                await self.docker.recreate(container, env=env)
        return f"{kind} {container}"

    async def _http_load(self, step: dict[str, Any]) -> str:
        url = str(step["url"])
        rps = max(1, int(step.get("rps", 10)))
        seconds = float(step.get("seconds", 10))
        method = str(step.get("method", "GET")).upper()
        counts = {"ok": 0, "error": 0}
        # optional cap on in-flight requests (default: rps * 10)
        limit = asyncio.Semaphore(max(1, int(step.get("concurrency") or rps * 10)))
        timeout = float(step.get("timeout", 30))

        async def hit() -> None:
            try:
                async with limit:
                    r = await self._http.request(method, url, timeout=timeout)
                counts["ok" if r.status_code < 500 else "error"] += 1
            except httpx.HTTPError:
                counts["error"] += 1

        pending: set[asyncio.Task[None]] = set()
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            tick = time.monotonic()
            for _ in range(rps):
                task = asyncio.create_task(hit())
                pending.add(task)
                task.add_done_callback(pending.discard)
            await asyncio.sleep(max(0.0, 1.0 - (time.monotonic() - tick)))
        if pending:
            await asyncio.wait(pending, timeout=timeout)
        return f"http_load {url}: {counts['ok']} ok, {counts['error']} errors"

    async def _run_steps(
        self, scenario: Scenario, steps: list[dict[str, Any]], run_id: str
    ) -> bool:
        log_lines: list[str] = []
        ok = True
        error: str | None = None
        started = time.monotonic()
        for step in steps:
            try:
                line = await self._step(scenario, step)
            except Exception as exc:  # noqa: BLE001
                line = f"{step.get('type')} failed: {exc}"
                ok, error = False, line
                log_lines.append(line)
                log.warning("chaos %s: %s", scenario.name, line)
                break
            log_lines.append(line)
            log.info("chaos %s: %s", scenario.name, line)
        async with self.db.session() as session:
            row = await session.get(ChaosRun, run_id)
            if row is not None:
                row.status = "succeeded" if ok else "failed"
                row.finished_at = now()
                row.log = log_lines
                row.error = error
                row.duration_seconds = round(time.monotonic() - started, 2)
                await session.commit()
        return ok

    async def _create_run(self, scenario: Scenario, kind: str) -> ChaosRun:
        row = ChaosRun(scenario=scenario.name, project=scenario.project, kind=kind, incident_ids=[])
        async with self.db.session() as session:
            session.add(row)
            await session.commit()
        await audit(
            self.db,
            "user",
            "chaos",
            f"{scenario.project or '-'}/{scenario.name}",
            f"{kind}: {scenario.title or scenario.name} (run {row.id})",
        )
        return row

    async def runs(self, limit: int = 50) -> list[ChaosRun]:
        async with self.db.session() as session:
            stmt = select(ChaosRun).order_by(ChaosRun.started_at.desc()).limit(limit)
            return list((await session.execute(stmt)).scalars())

    async def run(self, name: str) -> ChaosRun:
        scenario = self.get(name)
        if scenario is None:
            raise KeyError(name)
        row = await self._create_run(scenario, "inject")
        task = asyncio.create_task(self._run_steps(scenario, scenario.inject, row.id))
        self._tasks[row.id] = task
        task.add_done_callback(lambda _t, rid=row.id: self._tasks.pop(rid, None))
        return row

    async def recover(self, name: str) -> bool:
        scenario = self.get(name)
        if scenario is None:
            raise KeyError(name)
        row = await self._create_run(scenario, "recover")
        return await self._run_steps(scenario, scenario.recover, row.id)

    async def wait(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.gather(*self._tasks.values())
