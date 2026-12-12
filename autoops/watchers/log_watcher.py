"""Detects error bursts in container logs (alert ``LogErrorBurst``, source ``log_watch``).

Every interval the recent log lines of each running container of each *enabled* project are read
(Docker ``since`` the last line already seen, so a line is never read twice) and the error-ish
ones are counted. At least ``threshold`` error lines inside ``window`` seconds raise one alert per
container (critical when a traceback / panic / fatal is among them); it resolves once the
container has been quiet for a full window. No metrics are needed.

Containers AutoOps is acting on (``ExpectedDisruptions``) are skipped, so the noise of its own
restarts never fires an alert. AutoOps' own containers are ignored.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from autoops.agents.heuristics import cluster_errors, is_critical_line, is_error_line
from autoops.alerts import Alert, AlertStatus, Severity
from autoops.profiles import ProfileRegistry
from autoops.tools.docker import DockerAPI, ExpectedDisruptions, parse_docker_time

log = logging.getLogger(__name__)

IngestFn = Callable[[list[Alert], bool], Awaitable[Any]]
ALERT_NAME = "LogErrorBurst"
MAX_LINES_PER_READ = 2000
CONCURRENCY = 4
_TS_PREFIX = re.compile(r"^(\d{4}-\d\d-\d\dT\S+)\s?(.*)$", re.DOTALL)


def split_timestamp(line: str) -> tuple[datetime | None, str]:
    """``2026-11-02T10:00:00.123456789Z message`` -> (datetime, message)."""
    m = _TS_PREFIX.match(line)
    if m:
        ts = parse_docker_time(m.group(1))
        if ts is not None:
            return ts, m.group(2)
    return None, line


@dataclass
class _State:
    cursor: datetime | None = None  # timestamp of the newest line already processed
    previous: list[str] = field(default_factory=list)  # last raw lines (for untimestamped logs)
    errors: deque[tuple[datetime, str]] = field(default_factory=deque)
    firing: bool = False


def new_lines(state: _State, raw: list[str]) -> list[tuple[datetime | None, str]]:
    """The lines of `raw` not seen in an earlier read."""
    parsed = [split_timestamp(line) for line in raw]
    if all(ts is not None for ts, _ in parsed):
        fresh = [(ts, text) for ts, text in parsed if state.cursor is None or ts > state.cursor]  # type: ignore[operator]
        if fresh:
            state.cursor = max(ts for ts, _ in fresh if ts is not None)
    else:  # no timestamps: drop the overlap with the previous read
        k = min(len(state.previous), len(raw))
        while k > 0 and state.previous[-k:] != raw[:k]:
            k -= 1
        fresh = parsed[k:]
    state.previous = raw[-50:]
    return fresh


class LogWatcher:
    def __init__(
        self,
        docker: DockerAPI,
        registry: Callable[[], ProfileRegistry],
        ingest: IngestFn,
        disruptions: ExpectedDisruptions,
        *,
        interval: float = 15.0,
        threshold: int = 15,
        window: float = 60.0,
    ):
        self.docker = docker
        self._registry = registry
        self._ingest = ingest
        self.disruptions = disruptions
        self.interval = interval
        self.threshold = threshold
        self.window = window
        self._states: dict[str, _State] = {}
        self.last_scan_at: datetime | None = None
        self.containers_scanned = 0
        self.lines_read = 0  # total lines read in the last scan (readiness reports it)

    # ---- one pass ----

    async def tick(self) -> None:
        targets: list[tuple[str, str, str]] = []
        for profile in self._registry().enabled():
            for name, svc in profile.services.items():
                targets.append((profile.project, name, svc.container))
        self._states = {c: s for c, s in self._states.items() if c in {t[2] for t in targets}}
        me = await self.docker.self_container_id()
        sem = asyncio.Semaphore(CONCURRENCY)
        counters = {"lines": 0, "containers": 0}

        async def guarded(project: str, service: str, container: str) -> None:
            async with sem:
                try:
                    await self._scan(project, service, container, me, counters)
                except Exception:
                    log.exception("log scan of %s failed", container)

        await asyncio.gather(*(guarded(*t) for t in targets))
        self.last_scan_at = datetime.now(UTC)
        self.containers_scanned = counters["containers"]
        self.lines_read = counters["lines"]

    async def _scan(
        self, project: str, service: str, container: str, me: str | None, counters: dict[str, int]
    ) -> None:
        if container == me or container.startswith("autoops"):
            return
        now = datetime.now(UTC)
        state = self._states.setdefault(container, _State())
        info = await self.docker.container_info(container)
        if self.disruptions.is_expected(container):
            # AutoOps is restarting / fixing it: swallow whatever it logs meanwhile
            state.cursor = now
            state.errors.clear()
            return
        if info is not None and info.state == "running":
            counters["containers"] += 1
            since = state.cursor or now - timedelta(seconds=self.window)
            raw = await self.docker.logs(container, tail=MAX_LINES_PER_READ, since=since)
            counters["lines"] += len(raw)
            for ts, text in new_lines(state, raw):
                if text.strip() and is_error_line(text):
                    state.errors.append((ts or now, text.strip()))
        cutoff = now - timedelta(seconds=self.window)
        while state.errors and state.errors[0][0] < cutoff:
            state.errors.popleft()
        if not state.firing and len(state.errors) >= self.threshold:
            await self._fire(project, service, container, state)
        elif state.firing and not state.errors:
            await self._resolve(project, service, container, state)

    # ---- alerts ----

    def _labels(self, project: str, service: str, container: str) -> dict[str, str]:
        return {"project": project, "service": service, "container": container}

    async def _fire(self, project: str, service: str, container: str, state: _State) -> None:
        lines = [text for _, text in state.errors]
        critical = [ln for ln in lines if is_critical_line(ln)]
        top = cluster_errors(lines, limit=3)
        sample = (critical[0] if critical else top[0][0])[:300]
        labels = {
            **self._labels(project, service, container),
            "sample": sample,
            "error_count": str(len(lines)),
            "window_seconds": str(int(self.window)),
        }
        examples = "\n".join(f"- x{n}: {text[:200]}" for text, n in top)
        alert = Alert(
            source="log_watch",
            name=ALERT_NAME,
            severity=Severity.CRITICAL if critical else Severity.WARNING,
            project=project,
            service=service,
            summary=f"{len(lines)} error lines in {int(self.window)} s in {container}",
            description=f"Error burst in the logs of {container}:\n{examples}",
            labels=labels,
        )
        await self._ingest([alert], False)
        state.firing = True
        log.info("LogErrorBurst on %s/%s (%d lines)", project, service, len(lines))

    async def _resolve(self, project: str, service: str, container: str, state: _State) -> None:
        alert = Alert(
            source="log_watch",
            name=ALERT_NAME,
            status=AlertStatus.RESOLVED,
            severity=Severity.WARNING,
            project=project,
            service=service,
            summary=f"{container} logs are quiet again",
            labels=self._labels(project, service, container),
        )
        await self._ingest([alert], False)
        state.firing = False

    # ---- loop ----

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("log watcher pass failed")
            await asyncio.sleep(self.interval)
