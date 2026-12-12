"""The agent's tools: thin read-only wrappers around AutoOps's own collectors.

Nothing here can change anything. Every argument is checked against the project's profile, and a
tool never raises: a failure is returned as text, which the model sees as an observation.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from autoops.agents import heuristics as h
from autoops.db import Postmortem
from autoops.graph.context import GraphContext
from autoops.profiles import ProjectProfile, Service
from autoops.tools.datastores import (
    mongo_snapshot,
    mysql_snapshot,
    postgres_snapshot,
    redis_snapshot,
)
from autoops.tools.git import client_for
from autoops.tools.prometheus import PrometheusError, standard_queries

log = logging.getLogger(__name__)

TOOL_TIMEOUT_SECONDS = 20.0
MAX_OUTPUT_CHARS = 2500
MAX_LOG_LINES = 300
SNAPSHOTS = {
    "redis": redis_snapshot,
    "postgres": postgres_snapshot,
    "mysql": mysql_snapshot,
    "mongo": mongo_snapshot,
}


class ToolError(ValueError):
    pass


@dataclass
class ToolContext:
    ctx: GraphContext
    profile: ProjectProfile | None
    incident: dict[str, Any]

    def service(self, name: str | None) -> tuple[str, Service]:
        services = self.profile.services if self.profile else {}
        if not name or name not in services:
            raise ToolError(f"unknown service {name!r}; valid: {', '.join(services) or 'none'}")
        return name, services[name]

    def since(self) -> datetime:
        try:
            started = datetime.fromisoformat(self.incident.get("started_at") or "")
        except ValueError:
            started = datetime.now(UTC)
        return started - timedelta(minutes=15)


async def _get_logs(
    t: ToolContext, service: str | None, query: str | None, lines: int | None
) -> str:
    name, svc = t.service(service)
    tail = max(10, min(lines or 100, MAX_LOG_LINES))
    # with a filter, search the widest window and keep the last matches
    raw = await t.ctx.docker.logs(
        svc.container, tail=MAX_LOG_LINES if query else tail, since=t.since()
    )
    if query:
        matching = [ln[-300:] for ln in raw if query.lower() in ln.lower()]
        return "\n".join(matching[-20:]) or f"no log line of {name} contains {query!r}"
    signals, errors, http5 = h.scan_logs(raw, name, t.profile)
    out = [f"{len(raw)} lines, {errors} error line(s), {http5} HTTP 5xx"]
    out += [f"signature: {s['description']} (x{s['count']}): {s['line']}" for s in signals[:4]]
    out += [f"[x{n}] {example[:300]}" for example, n in h.cluster_errors(raw)]
    out += ["last lines:", *(ln[-300:] for ln in raw[-6:])]
    return "\n".join(out)


async def _get_metrics(t: ToolContext, service: str | None, **_: Any) -> str:
    name, svc = t.service(service)
    assert t.profile is not None
    out: list[str] = []
    if t.ctx.docker is not None:
        stats = await t.ctx.docker.stats(svc.container)
        if stats is not None:
            memory = (
                f"{stats.memory_bytes / 1e6:.1f} MB" if stats.memory_bytes is not None else "n/a"
            )
            out.append(f"docker stats: CPU {stats.cpu_percent}%, memory {memory}")
    prom = t.ctx.prometheus
    if prom is None or not await prom.ready():
        return "\n".join([*out, "Prometheus is not available"])
    end = datetime.now(UTC)
    start = min(t.since(), end - timedelta(minutes=15))
    for q in standard_queries(svc.type, t.profile.project, name, svc.container):
        try:
            series = await prom.query_range(q.promql, start, end)
        except PrometheusError as exc:
            out.append(f"{q.name}: query failed ({exc})")
            continue
        if not series or series[0].last is None:
            continue
        last = series[0].last
        high = q.threshold is not None and last > q.threshold
        out.append(
            f"{q.name}: last {last:.4g}, max {series[0].max or last:.4g}"
            + (" (abnormal)" if high else "")
        )
    return "\n".join(out) or "no data"


async def _get_container_state(t: ToolContext, service: str | None, **_: Any) -> str:
    name, svc = t.service(service)
    info = await t.ctx.docker.container_info(svc.container)
    if info is None:
        return f"container {svc.container} is missing"
    out = [
        f"{name} ({svc.container}): state {info.state}, health {info.health}, "
        f"exit code {info.exit_code}, OOM-killed {info.oom_killed}, "
        f"restarts {info.restart_count}, image {info.image}, "
        f"started {info.started_at.isoformat() if info.started_at else '-'}"
    ]
    events = await t.ctx.docker.events(since=t.since(), containers=[svc.container])
    for event in events[-15:]:
        out.append(f"event: {event.get('Action') or event.get('status')} at {event.get('time')}")
    return "\n".join(out)


async def _inspect_datastore(t: ToolContext, service: str | None, **_: Any) -> str:
    name, svc = t.service(service)
    snapshot = SNAPSHOTS.get(svc.type)
    if snapshot is None:
        raise ToolError(f"{name} has type {svc.type!r}; only {', '.join(SNAPSHOTS)} can be read")
    return json.dumps(await snapshot(t.ctx.docker, svc.container), default=str)


async def _check_health(t: ToolContext, service: str | None, **_: Any) -> str:
    _, svc = t.service(service)
    probe = await t.ctx.prober.probe_service(t.ctx.docker, svc)
    return f"{'OK' if probe.ok else 'FAILING'}: {probe.detail}\n{probe.body}"


async def _recent_commits(t: ToolContext, **_: Any) -> str:
    repo = t.profile.repository if t.profile else None
    client, reason = client_for(t.ctx.git, t.profile)
    if repo is None or client is None:
        raise ToolError(reason)
    commits = await client.recent_commits(repo.url, repo.default_branch)
    return "\n".join(f"{c['sha']} {c['date']} {c['message']}" for c in commits) or "no commits"


async def _search_postmortems(t: ToolContext, query: str | None, **_: Any) -> str:
    if not query:
        raise ToolError("`query` is required")
    matches = await t.ctx.knowledge.search(
        query, limit=3, project=t.profile.project if t.profile else None
    )
    if not matches:
        return "no similar past incident"
    out = []
    async with t.ctx.db.session() as session:
        for match in matches:
            row = await session.get(Postmortem, match.postmortem_id)
            detail = (
                f"\n  root cause: {row.root_cause[:400]}\n  resolution: {row.resolution[:300]}"
                if row
                else ""
            )
            out.append(f"{match.title} (score {match.score:.2f}){detail}")
    return "\n".join(out)


@dataclass(frozen=True)
class Tool:
    description: str
    run: Callable[..., Awaitable[str]]
    needs_docker: bool = False


TOOLS: dict[str, Tool] = {
    "get_logs": Tool(
        "container logs of `service`; optional `query` substring filter and `lines`",
        _get_logs,
        needs_docker=True,
    ),
    "get_metrics": Tool("CPU, memory and Prometheus metrics of `service`", _get_metrics),
    "get_container_state": Tool(
        "state, exit code, OOM flag, restarts and lifecycle events of `service`",
        _get_container_state,
        needs_docker=True,
    ),
    "inspect_datastore": Tool(
        "memory / connection usage of a redis, postgres, mysql or mongo `service`",
        _inspect_datastore,
        needs_docker=True,
    ),
    "check_health": Tool("probe the health endpoint of `service`", _check_health),
    "recent_commits": Tool("latest commits of the project's repository", _recent_commits),
    "search_postmortems": Tool("similar past incidents for `query`", _search_postmortems),
}


def available_tools(t: ToolContext) -> dict[str, Tool]:
    """The tools that can work in this deployment (no Docker, no repository ... -> not offered)."""
    services = bool(t.profile and t.profile.services)
    out: dict[str, Tool] = {}
    for name, tool in TOOLS.items():
        if name == "recent_commits":
            ok = bool(t.profile and t.profile.repository)
        elif name == "search_postmortems":
            ok = t.ctx.knowledge is not None
        else:
            ok = services and not (tool.needs_docker and t.ctx.docker is None)
        if ok:
            out[name] = tool
    return out


async def run_tool(
    t: ToolContext, name: str, *, service: str | None, query: str | None, lines: int | None
) -> str:
    """Run one tool. Always returns text; errors are reported as "error: ..."."""
    tools = available_tools(t)
    tool = tools.get(name)
    if tool is None:
        return f"error: unknown tool {name!r}; available: {', '.join(tools) or 'none'}"
    try:
        output = await asyncio.wait_for(
            tool.run(t, service=service, query=query, lines=lines), TOOL_TIMEOUT_SECONDS
        )
    except ToolError as exc:
        return f"error: {exc}"
    except Exception as exc:  # noqa: BLE001  # a broken collector must not break the diagnosis
        log.info("agent tool %s failed: %s", name, exc)
        return f"error: {name} failed: {exc.__class__.__name__}: {str(exc)[:300]}"
    return output[:MAX_OUTPUT_CHARS]
