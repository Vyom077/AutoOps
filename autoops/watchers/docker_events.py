"""Turns Docker container events into incidents (source ``docker_events``).

`die` with a non-zero exit code, `oom` and `health_status: unhealthy` of containers that belong
to an *enabled* project become alerts. Events caused by AutoOps' own actions are ignored, and
repeated health-check flaps inside the dedupe window only group into an already-open incident;
repeated crashes / OOM kills always open an incident, labelled `recurrence`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from autoops.alerts import Alert, Severity
from autoops.profiles import ProfileRegistry
from autoops.tools.docker import COMPOSE_PROJECT, COMPOSE_SERVICE, DockerAPI, ExpectedDisruptions

log = logging.getLogger(__name__)

IngestFn = Callable[[list[Alert], bool], Awaitable[Any]]


def classify(event: dict[str, Any]) -> tuple[str, Severity, str] | None:
    """Return (alert name, severity, summary template) for interesting events."""
    if event.get("Type", "container") != "container":
        return None
    action = event.get("Action") or event.get("status") or ""
    attrs = (event.get("Actor") or {}).get("Attributes") or {}
    if action == "die":
        code = str(attrs.get("exitCode", "0"))
        if code == "0":
            return None
        return "ContainerDied", Severity.CRITICAL, f"{{name}} exited with code {code}"
    if action == "oom":
        return "ContainerOOMKilled", Severity.CRITICAL, "{name} was killed: out of memory"
    if action.startswith("health_status") and action.split(":", 1)[-1].strip() == "unhealthy":
        return "ContainerUnhealthy", Severity.WARNING, "{name} healthcheck is failing"
    return None


class DockerEventsWatcher:
    def __init__(
        self,
        docker: DockerAPI,
        registry: Callable[[], ProfileRegistry],
        ingest: IngestFn,
        disruptions: ExpectedDisruptions,
        dedupe_minutes: Callable[[], int],
    ):
        self.docker = docker
        self._registry = registry
        self._ingest = ingest
        self.disruptions = disruptions
        self._dedupe_minutes = dedupe_minutes
        self._last: dict[tuple[str, str], float] = {}
        self.handled = 0

    def to_alert(self, event: dict[str, Any]) -> Alert | None:
        kind = classify(event)
        if kind is None:
            return None
        name_, severity, template = kind
        attrs = (event.get("Actor") or {}).get("Attributes") or {}
        container = str(attrs.get("name") or "").lstrip("/")
        if not container or self.disruptions.is_expected(container):
            return None
        registry = self._registry()
        found = registry.find_container(container)
        if found is None and attrs.get(COMPOSE_PROJECT):
            for profile in registry.profiles.values():
                if (
                    profile.compose_project == attrs[COMPOSE_PROJECT]
                    and attrs.get(COMPOSE_SERVICE) in profile.services
                ):
                    found = (profile, attrs[COMPOSE_SERVICE])
                    break
        if found is None:
            return None
        profile, service = found
        if not profile.enabled:
            return None
        ts = event.get("timeNano")
        when = (
            datetime.fromtimestamp(ts / 1e9, UTC)
            if ts
            else datetime.fromtimestamp(event.get("time") or time.time(), UTC)
        )
        labels = {
            "project": profile.project,
            "service": service,
            "container": container,
            "event": str(event.get("Action") or event.get("status")),
        }
        if "exitCode" in attrs:
            labels["exit_code"] = str(attrs["exitCode"])
        summary = template.format(name=container)
        return Alert(
            source="docker_events",
            name=name_,
            severity=severity,
            project=profile.project,
            service=service,
            summary=summary,
            description=f"Docker event `{labels['event']}` for container {container}.",
            labels=labels,
            starts_at=when,
            raw=event,
        )

    async def handle(self, event: dict[str, Any]) -> bool:
        alert = self.to_alert(event)
        if alert is None:
            return False
        key = (alert.labels["container"], alert.name)
        now = time.monotonic()
        window = self._dedupe_minutes() * 60
        last = self._last.get(key)
        recent = last is not None and now - last < window
        # Health checks flap, so a repeat inside the window only joins an open incident.
        # A crash / OOM kill shortly after a fix is a recurrence and always opens one.
        group_only = recent and alert.labels["event"].startswith("health_status")
        if recent and not group_only:
            alert.labels["recurrence"] = "true"
        self._last[key] = now
        await self._ingest([alert], group_only)
        self.handled += 1
        return True

    async def run(self) -> None:
        backoff = 1.0
        while True:
            try:
                async for event in self.docker.event_stream():
                    backoff = 1.0
                    try:
                        await self.handle(event)
                    except Exception:
                        log.exception("failed to handle docker event")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("docker event stream error: %s (retry in %.0fs)", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)
