"""Live service status (Docker) for the dashboard, and a loop broadcasting `service.health`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from autoops.events import EventBus
from autoops.profiles import ProfileRegistry, ProjectProfile
from autoops.schemas import ServiceStatus
from autoops.tools.docker import DockerAPI

log = logging.getLogger(__name__)

_STATES = {"running", "exited", "restarting", "paused"}
_HEALTH = {"healthy", "unhealthy", "starting"}


async def collect_service_statuses(
    docker: DockerAPI | None,
    profile: ProjectProfile,
    open_incidents: dict[str, int] | None = None,
    with_stats: bool = True,
) -> list[ServiceStatus]:
    open_incidents = open_incidents or {}

    async def one(name: str) -> ServiceStatus:
        svc = profile.services[name]
        base = {
            "project": profile.project,
            "service": name,
            "container": svc.container,
            "open_incidents": open_incidents.get(name, 0),
        }
        if docker is None:
            return ServiceStatus(state="unknown", health="none", **base)
        try:
            info = await docker.container_info(svc.container)
        except Exception as exc:  # noqa: BLE001
            log.debug("inspect %s failed: %s", svc.container, exc)
            return ServiceStatus(state="unknown", health="none", **base)
        if info is None:
            return ServiceStatus(state="missing", health="none", **base)
        stats = (
            await docker.stats(svc.container) if with_stats and info.state == "running" else None
        )
        state = (
            info.state
            if info.state in _STATES
            else ("exited" if info.state in ("dead", "created") else "unknown")
        )
        return ServiceStatus(
            state=state,  # type: ignore[arg-type]
            health=info.health if info.health in _HEALTH else "none",  # type: ignore[arg-type]
            cpu_percent=stats.cpu_percent if stats else None,
            memory_bytes=stats.memory_bytes if stats else None,
            memory_limit_bytes=stats.memory_limit_bytes if stats else None,
            restart_count=info.restart_count,
            image=info.image,
            uptime_seconds=round(info.uptime_seconds, 1)
            if info.uptime_seconds is not None
            else None,
            **base,
        )

    return list(await asyncio.gather(*(one(n) for n in profile.services)))


class ServiceMonitor:
    def __init__(
        self,
        docker: DockerAPI,
        registry: Callable[[], ProfileRegistry],
        bus: EventBus,
        open_incidents: Callable[[str], Awaitable[dict[str, int]]],
        interval: float,
    ):
        self.docker = docker
        self._registry = registry
        self.bus = bus
        self._open_incidents = open_incidents
        self.interval = interval

    async def tick(self) -> int:
        published = 0
        for profile in self._registry().enabled():
            counts = await self._open_incidents(profile.project)
            for status in await collect_service_statuses(self.docker, profile, counts):
                self.bus.publish("service.health", status)
                published += 1
        return published

    async def run(self) -> None:
        while True:
            try:
                if self.bus.subscriber_count:
                    await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("service monitor tick failed: %s", exc)
            await asyncio.sleep(self.interval)
