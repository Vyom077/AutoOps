"""Probes the ``health`` URL of every service that has one (alert ``HealthProbeFailing``,
source ``health_probe``).

After ``failures`` consecutive failed probes a critical alert is raised; the first success
resolves it. Stopped containers are skipped (the Docker events watcher owns those), as are
disabled projects, containers AutoOps is restarting, containers still starting up, and URLs
whose host does not resolve from AutoOps (that is a network problem, not a failing service:
readiness reports it and offers to join the network).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from autoops.alerts import Alert, AlertStatus, Severity
from autoops.profiles import ProfileRegistry
from autoops.tools.docker import DockerAPI, ExpectedDisruptions
from autoops.tools.health import HealthProber

log = logging.getLogger(__name__)

IngestFn = Callable[[list[Alert], bool], Awaitable[Any]]
ALERT_NAME = "HealthProbeFailing"
CONCURRENCY = 8

Key = tuple[str, str]  # (project, service)


class HealthProbeWatcher:
    def __init__(
        self,
        docker: DockerAPI | None,
        registry: Callable[[], ProfileRegistry],
        ingest: IngestFn,
        prober: HealthProber,
        disruptions: ExpectedDisruptions,
        *,
        interval: float = 15.0,
        failures: int = 3,
        timeout: float = 3.0,
    ):
        self.docker = docker
        self._registry = registry
        self._ingest = ingest
        self.prober = prober
        self.disruptions = disruptions
        self.interval = interval
        self.failures = failures
        self.timeout = timeout
        self._fails: dict[Key, int] = {}
        self._alerting: set[Key] = set()
        self._unreachable_warned: set[Key] = set()
        self.last_probe_at: datetime | None = None
        self.probed = 0

    async def tick(self) -> None:
        targets = [
            (profile.project, name, svc.container, svc.health)
            for profile in self._registry().enabled()
            for name, svc in profile.services.items()
            if svc.health
        ]
        keep = {(p, s) for p, s, _, _ in targets}
        self._fails = {k: v for k, v in self._fails.items() if k in keep}
        self._alerting &= keep
        sem = asyncio.Semaphore(CONCURRENCY)
        count = 0

        async def guarded(project: str, service: str, container: str, url: str) -> None:
            nonlocal count
            async with sem:
                try:
                    if await self._probe(project, service, container, url):
                        count += 1
                except Exception:
                    log.exception("health probe of %s/%s failed", project, service)

        await asyncio.gather(*(guarded(*t) for t in targets))  # type: ignore[arg-type]
        self.last_probe_at = datetime.now(UTC)
        self.probed = count

    async def _probe(self, project: str, service: str, container: str, url: str) -> bool:
        """Probe one service. Returns whether a probe was actually made."""
        key = (project, service)
        if self.disruptions.is_expected(container):
            self._fails.pop(key, None)
            return False
        if self.docker is not None:
            info = await self.docker.container_info(container)
            if info is None or info.state != "running" or info.health == "starting":
                self._fails.pop(key, None)  # stopped: the events watcher owns it
                return False
        result = await self.prober.probe_http(url, timeout=self.timeout)
        if result.ok:
            self._fails.pop(key, None)
            self._unreachable_warned.discard(key)
            if key in self._alerting:
                await self._send(project, service, container, url, "", resolved=True)
                self._alerting.discard(key)
            return True
        if result.error_kind == "dns":
            if key not in self._unreachable_warned:
                self._unreachable_warned.add(key)
                log.warning(
                    "health URL %s of %s/%s does not resolve from AutoOps; not probing it until "
                    "AutoOps joins the project's Docker network (Readiness -> Join network)",
                    url,
                    project,
                    service,
                )
            return True
        fails = self._fails.get(key, 0) + 1
        self._fails[key] = fails
        if fails >= self.failures and key not in self._alerting:
            await self._send(project, service, container, url, result.detail, resolved=False)
            self._alerting.add(key)
        return True

    async def _send(
        self, project: str, service: str, container: str, url: str, error: str, *, resolved: bool
    ) -> None:
        labels = {
            "project": project,
            "service": service,
            "container": container,
            "url": url,
            "error": error[:300],
        }
        alert = Alert(
            source="health_probe",
            name=ALERT_NAME,
            status=AlertStatus.RESOLVED if resolved else AlertStatus.FIRING,
            severity=Severity.CRITICAL,
            project=project,
            service=service,
            summary=(
                f"{service} health check is answering again"
                if resolved
                else f"{service} health check failed {self.failures} times in a row"
            ),
            description="" if resolved else f"{error}\nURL: {url}",
            labels=labels,
        )
        await self._ingest([alert], False)

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("health prober pass failed")
            await asyncio.sleep(self.interval)
