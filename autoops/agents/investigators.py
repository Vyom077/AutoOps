"""Triage and the four parallel investigators: logs, metrics, changes, knowledge."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from autoops.agents import heuristics as h
from autoops.db import IncidentStatus, Postmortem, StepStatus
from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.profiles import ProjectProfile
from autoops.schemas import Evidence
from autoops.tools.datastores import (
    mongo_snapshot,
    mysql_snapshot,
    postgres_snapshot,
    redis_snapshot,
)
from autoops.tools.prometheus import PrometheusError, hot_path_queries, standard_queries

log = logging.getLogger(__name__)

DATASTORE_TYPES = ("postgres", "redis", "qdrant", "mysql", "mongo", "database", "cache")
CHANGE_EVENTS = {"create", "destroy", "die", "kill", "oom", "restart", "start", "stop"}


def _started_at(state: IncidentState) -> datetime:
    raw = state["incident"].get("started_at")
    try:
        return datetime.fromisoformat(raw) if raw else datetime.now(UTC)
    except ValueError:
        return datetime.now(UTC)


def _profile(ctx: GraphContext, state: IncidentState) -> ProjectProfile | None:
    return ctx.profile(state["incident"].get("project"))


# --------------------------------------------------------------------------------------
# triage
# --------------------------------------------------------------------------------------


def _git_client(ctx: GraphContext, profile: ProjectProfile) -> Any:
    from autoops.tools.git import client_for

    return client_for(ctx.git, profile)[0]


async def triage(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    await ctx.update_incident(inc["id"], status=IncidentStatus.INVESTIGATING)
    profile = _profile(ctx, state)
    service = inc.get("service")
    svc = profile.services.get(service) if profile and service else None
    async with ctx.step(inc["id"], run, "triage", f"Triaging {inc['alert_name']}") as step:
        out: dict[str, Any] = {
            "known_project": profile is not None,
            "service": service,
            "container": svc.container if svc else inc.get("labels", {}).get("container"),
            "service_type": svc.type if svc else None,
            "critical": bool(svc and svc.critical),
            "health_ok": None,
            "health_body": "",
        }
        lines = [f"**{inc['alert_name']}** ({inc['severity']}) from `{inc['source']}`"]
        if profile is None:
            lines.append("Project is not onboarded: investigating with limited context.")
        elif svc is None:
            lines.append(f"Service not identified in project `{profile.project}`.")
        else:
            crit = "critical " if svc.critical else ""
            lines.append(
                f"Affected: {crit}{svc.type} service `{service}` (container `{svc.container}`)."
            )
            probe = await ctx.prober.probe_service(ctx.docker, svc)
            out["health_ok"] = probe.ok
            out["health_body"] = probe.body
            step.evidence.append(
                Evidence(
                    kind="health",
                    title=f"{service} health: {'OK' if probe.ok else 'FAILING'}",
                    content=probe.detail + (f"\n{probe.body}" if probe.body else ""),
                    source=svc.health or svc.container,
                )
            )
            lines.append(f"Health check: {'passing' if probe.ok else 'failing'} ({probe.detail}).")
        if inc.get("alert_count", 1) > 1:
            lines.append(f"Grouped {inc['alert_count']} repeated alerts.")
        labels = inc.get("labels") or {}
        step.evidence.append(
            Evidence(
                kind="event",
                title=f"Alert {inc['alert_name']}",
                content="\n".join(
                    [inc.get("summary") or "", inc.get("description") or ""]
                    + [f"{k}={v}" for k, v in sorted(labels.items())]
                ).strip(),
                source=inc["source"],
            )
        )
        step.summary = "\n".join(lines)
    return {"triage": out}


# --------------------------------------------------------------------------------------
# logs
# --------------------------------------------------------------------------------------


class LogSummary(BaseModel):
    summary: str = Field(description="2-4 line markdown summary of what the logs show")


async def logs_agent(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    profile = _profile(ctx, state)
    service = inc.get("service")
    triage_out = state.get("triage") or {}
    container = triage_out.get("container")
    title = f"Scanning {container} logs" if container else "Scanning container logs"
    result: dict[str, Any] = {"signals": [], "error_lines": 0, "http_5xx": 0, "summary": ""}
    try:
        async with ctx.step(inc["id"], run, "logs", title) as step:
            if ctx.docker is None:
                step.status = StepStatus.SKIPPED
                step.summary = "Docker is not available; logs were not collected."
                return {"logs": result, "evidence_steps": [step.id]}
            tail = ctx.settings.investigation_log_lines
            since = _started_at(state) - timedelta(minutes=15)
            targets: list[tuple[str, str, int]] = []
            if profile is not None:
                if service in profile.services:
                    targets.append((service, profile.services[service].container, tail))
                for name, svc in profile.services.items():
                    if name != service:
                        targets.append((name, svc.container, max(20, tail // 4)))
            elif container:
                targets.append((service or container, container, tail))

            async def fetch(name: str, cont: str, n: int) -> tuple[str, str, list[str]]:
                try:
                    return name, cont, await ctx.docker.logs(cont, tail=n, since=since)  # type: ignore[union-attr]
                except Exception as exc:  # noqa: BLE001
                    return name, cont, [f"<could not read logs: {exc}>"]

            fetched = await asyncio.gather(*(fetch(*t) for t in targets))
            signals: list[dict[str, Any]] = []
            for name, cont, lines in fetched:
                sigs, errors, http5 = h.scan_logs(lines, name, profile)
                signals += sigs
                if name == service:
                    result["error_lines"] = errors
                    result["http_5xx"] = http5
                clusters = h.cluster_errors(lines)
                if name == service or sigs or clusters:
                    excerpt = [s["line"] for s in sigs[:3]]
                    excerpt += [f"[x{n}] {ex}" for ex, n in clusters if ex not in excerpt]
                    if not excerpt and name == service:
                        excerpt = [ln[-300:] for ln in lines[-8:]]
                    if excerpt:
                        step.evidence.append(
                            Evidence(
                                kind="log",
                                title=f"{cont}: {errors} error line(s) in last {len(lines)}",
                                content="\n".join(excerpt[:10]),
                                source=cont,
                            )
                        )
            signals += h.health_signals(triage_out.get("health_body") or "", profile, service or "")
            # dedupe by (id, service)
            uniq: dict[tuple[str, str], dict[str, Any]] = {}
            for s in signals:
                uniq.setdefault((s["id"], s["service"]), s)
            result["signals"] = list(uniq.values())
            lines_out = [
                f"- **{s['description']}** in `{s['seen_in']}` (x{s['count']})"
                for s in result["signals"]
            ] or [f"No known failure signature; {result['error_lines']} error line(s)."]
            heuristic_summary = "\n".join(lines_out[:5])
            llm_summary = None
            if ctx.llm.online and step.evidence:
                prompt = "\n\n".join(f"### {e.title}\n{e.content}" for e in step.evidence[:6])
                llm_summary = await ctx.llm.structured(
                    "fast",
                    "You are an SRE. Summarize what these container log excerpts reveal about "
                    f"the incident '{inc['alert_name']}' in 2-4 short markdown lines.",
                    prompt[:12000],
                    LogSummary,
                )
            if llm_summary is not None:
                step.summary = llm_summary.value.summary
                step.model, step.tokens = llm_summary.model, llm_summary.tokens
            else:
                step.summary = heuristic_summary
            result["summary"] = step.summary
            return {"logs": result, "evidence_steps": [step.id]}
    except Exception as exc:  # noqa: BLE001
        log.warning("logs agent failed: %s", exc)
        return {"logs": result}


# --------------------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------------------


async def _hot_paths(prom: Any, project: str, service: str) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for kind, promql in hot_path_queries(project, service).items():
        try:
            series = await prom.query(promql)
        except PrometheusError:
            continue
        rows = [
            {"path": s.labels.get("path", "?"), "value": s.last}
            for s in series
            if s.last is not None and not math.isnan(s.last) and s.last > 0
        ]
        out[kind] = sorted(rows, key=lambda r: r["value"], reverse=True)[:3]
    return out


async def metrics_agent(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    profile = _profile(ctx, state)
    service = inc.get("service")
    result: dict[str, Any] = {"anomalies": [], "datastores": {}, "summary": ""}
    try:
        async with ctx.step(inc["id"], run, "metrics", "Querying Prometheus metrics") as step:
            services: list[str] = []
            if profile is not None:
                if service in profile.services:
                    services.append(service)
                services += [
                    n
                    for n, s in profile.services.items()
                    if s.type in DATASTORE_TYPES and n != service
                ]
            if ctx.docker is not None and profile is not None and service in profile.services:
                stats = await ctx.docker.stats(profile.services[service].container)
                if stats is not None:
                    mem = (
                        f"{stats.memory_bytes / 1e6:.1f} MB"
                        if stats.memory_bytes is not None
                        else "n/a"
                    )
                    step.evidence.append(
                        Evidence(
                            kind="metric",
                            title=f"{service} container stats (docker)",
                            content=f"CPU {stats.cpu_percent}% · memory {mem}",
                            source=profile.services[service].container,
                        )
                    )
            if ctx.docker is not None and profile is not None:
                await _inspect_datastores(ctx, profile, services, step, result)
            prom = ctx.prometheus
            if prom is None or not services or not await prom.ready():
                if not step.evidence:
                    step.status = StepStatus.SKIPPED
                step.summary = "\n".join(
                    [_anomaly_line(a) for a in result["anomalies"]]
                    + [
                        "No Prometheus is configured; metrics were skipped (Docker state, logs and "
                        "health probes are used instead)."
                        if prom is None
                        else "Prometheus is not reachable; metrics were not queried."
                    ]
                )
                result["summary"] = step.summary
                return {"metrics": result, "evidence_steps": [step.id]}
            end = datetime.now(UTC)
            start = min(_started_at(state) - timedelta(minutes=10), end - timedelta(minutes=15))
            assert profile is not None

            async def run_query(svc_name: str, q: Any) -> tuple[str, Any, Any]:
                try:
                    series = await prom.query_range(q.promql, start, end)
                except PrometheusError as exc:
                    return svc_name, q, exc
                return svc_name, q, series

            jobs = []
            for name in services:
                svc = profile.services[name]
                for q in standard_queries(svc.type, profile.project, name, svc.container):
                    jobs.append(run_query(name, q))
            results = await asyncio.wait_for(asyncio.gather(*jobs), timeout=30)
            for name, q, series in results:
                if isinstance(series, Exception) or not series:
                    continue
                s = series[0]
                last = s.last
                if last is None:
                    continue
                abnormal = q.threshold is not None and (last > q.threshold)
                if q.name.endswith(" up") or q.name == "scrape target up":
                    abnormal = last < 1
                if abnormal:
                    result["anomalies"].append(
                        {"name": f"{name}: {q.name}", "value": last, "service": name}
                    )
                if abnormal or name == service:
                    step.evidence.append(
                        Evidence(
                            kind="metric",
                            title=f"{name}: {q.name} = {last:.3g}"
                            + (" (abnormal)" if abnormal else ""),
                            content=f"last {last:.4g}, max {s.max:.4g} over the window"
                            if s.max is not None
                            else "",
                            data=s.sparkline()[-120:],
                            source=q.promql,
                        )
                    )
            if service and inc.get("alert_name") in ("HighLatency", "HighErrorRate"):
                result["hot_paths"] = await _hot_paths(prom, profile.project, service)
                for kind, rows in result["hot_paths"].items():
                    if rows:
                        unit = "s p95" if kind == "p95_latency_s" else "errors/s"
                        step.evidence.append(
                            Evidence(
                                kind="metric",
                                title=f"{service}: slowest routes"
                                if kind == "p95_latency_s"
                                else f"{service}: failing routes",
                                content="\n".join(
                                    f"{r['path']}  {r['value']:.3g} {unit}" for r in rows
                                ),
                                source=hot_path_queries(profile.project, service)[kind],
                            )
                        )
            if result["anomalies"]:
                step.summary = "\n".join(_anomaly_line(a) for a in result["anomalies"])
            else:
                step.summary = "No metric outside its normal range."
            for kind, label in (
                ("p95_latency_s", "slowest route"),
                ("errors_per_s", "failing route"),
            ):
                rows = (result.get("hot_paths") or {}).get(kind) or []
                if rows:
                    unit = "s p95" if kind == "p95_latency_s" else "errors/s"
                    step.summary += (
                        f"\n- {label}: `{rows[0]['path']}` ({rows[0]['value']:.3g} {unit})"
                    )
            result["summary"] = step.summary
            return {"metrics": result, "evidence_steps": [step.id]}
    except Exception as exc:  # noqa: BLE001
        log.warning("metrics agent failed: %s", exc)
        return {"metrics": result}


def _anomaly_line(a: dict[str, Any]) -> str:
    return f"- **{a['name']}** is abnormal ({a['value']:.3g})"


async def _inspect_datastores(
    ctx: GraphContext,
    profile: ProjectProfile,
    services: list[str],
    step: Any,
    result: dict[str, Any],
) -> None:
    """Datastore health tools: Redis memory + key patterns; Postgres / MySQL / MongoDB connection
    usage by state."""
    assert ctx.docker is not None
    for name in services:
        svc = profile.services[name]
        try:
            if svc.type == "redis":
                snap = await asyncio.wait_for(redis_snapshot(ctx.docker, svc.container), 15)
                prefixes = ", ".join(f"{p['prefix']}* ({p['keys']})" for p in snap["top_prefixes"])
                content = (
                    f"used {snap['used_memory'] / 1e6:.1f} MB of maxmemory "
                    f"{snap['maxmemory'] / 1e6:.1f} MB (policy {snap['policy']})\n"
                    f"top key prefixes in a {snap['sampled_keys']}-key sample: {prefixes or '-'}"
                )
                abnormal = (snap["ratio"] or 0) > 0.9
            elif svc.type == "postgres":
                snap = await asyncio.wait_for(postgres_snapshot(ctx.docker, svc.container), 15)
                if "error" in snap:
                    continue
                content = f"{snap['connections']}/{snap['max_connections']} connections\n" + (
                    "\n".join(
                        f"{g['count']} x {g['state']} app={g['application_name'] or '-'} "
                        f"(age {g['min_age_seconds']}-{g['max_age_seconds']} s)"
                        for g in snap["groups"]
                    )
                )
                abnormal = (snap["ratio"] or 0) > 0.8
            elif svc.type == "mysql":
                snap = await asyncio.wait_for(mysql_snapshot(ctx.docker, svc.container), 15)
                if "error" in snap:
                    continue
                content = f"{snap['connections']}/{snap['max_connections']} connections\n" + (
                    "\n".join(
                        f"{g['count']} x {g['state']} (age {g['min_age_seconds']}-"
                        f"{g['max_age_seconds']} s)"
                        for g in snap["groups"]
                    )
                )
                abnormal = (snap["ratio"] or 0) > 0.8
            elif svc.type == "mongo":
                snap = await asyncio.wait_for(mongo_snapshot(ctx.docker, svc.container), 15)
                if "error" in snap:
                    continue
                slow = "\n".join(
                    f"{o['op']} on {o['ns']} running {o['secs']} s" for o in snap["slow_operations"]
                )
                content = (
                    f"{snap['connections']}/{snap['max_connections']} connections, "
                    f"{snap['slow_count']} operation(s) running > 5 s\n{slow}"
                )
                abnormal = (snap["ratio"] or 0) > 0.8 or snap["slow_count"] > 0
            else:
                continue
        except Exception as exc:  # noqa: BLE001
            log.info("inspecting %s failed: %s", svc.container, exc)
            continue
        result["datastores"][name] = snap
        if abnormal:
            result["anomalies"].append(
                {"name": f"{name}: {svc.type} usage ratio", "value": snap["ratio"], "service": name}
            )
        step.evidence.append(
            Evidence(
                kind="health",
                title=f"{name} ({svc.type}) inspection" + (" (abnormal)" if abnormal else ""),
                content=content,
                source=svc.container,
            )
        )


# --------------------------------------------------------------------------------------
# changes
# --------------------------------------------------------------------------------------


async def changes_agent(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    profile = _profile(ctx, state)
    service = inc.get("service")
    result: dict[str, Any] = {
        "containers": {},
        "image_changed": False,
        "previous_image": None,
        "summary": "",
    }
    try:
        async with ctx.step(inc["id"], run, "changes", "Checking recent changes") as step:
            lines: list[str] = []
            if ctx.docker is not None and profile is not None:
                started = _started_at(state)
                containers = {name: svc.container for name, svc in profile.services.items()}
                infos = await asyncio.gather(
                    *(ctx.docker.container_info(c) for c in containers.values())
                )
                for (name, cont), info in zip(containers.items(), infos, strict=True):
                    if info is None:
                        result["containers"][name] = {"state": "missing"}
                        lines.append(f"- `{cont}` is **missing**")
                        continue
                    result["containers"][name] = {
                        "state": info.state,
                        "health": info.health,
                        "exit_code": info.exit_code,
                        "oom_killed": info.oom_killed,
                        "restart_count": info.restart_count,
                        "image": info.image,
                        "started_at": info.started_at.isoformat() if info.started_at else None,
                    }
                    if info.state != "running" or info.health == "unhealthy" or info.oom_killed:
                        extra = f", exit code {info.exit_code}" if info.state == "exited" else ""
                        oom = ", OOM-killed" if info.oom_killed else ""
                        lines.append(f"- `{cont}` is **{info.state}** ({info.health}{extra}{oom})")
                    if info.restart_count:
                        lines.append(f"- `{cont}` restarted {info.restart_count} time(s)")
                try:
                    events = await ctx.docker.events(
                        since=started - timedelta(minutes=30),
                        containers=list(containers.values()),
                    )
                except Exception:  # noqa: BLE001
                    events = []
                # A redeploy replaces a container: the old one is destroyed (or renamed) and a new
                # one created. A project that was simply started for the first time, next to an
                # unrelated older image of the same repository (python:3.12 vs python:3.14), is
                # NOT a bad deploy.
                service_container = containers.get(service or "")
                replaced = any(
                    (e.get("Action") or e.get("status") or "").split(":")[0]
                    in {"destroy", "rename"}
                    and (
                        service_container is None
                        or service_container
                        in {
                            ((e.get("Actor") or {}).get("Attributes") or {}).get("name"),
                            (e.get("Actor") or {}).get("ID"),
                            e.get("id"),
                        }
                        or not (e.get("Actor") or {}).get("Attributes")
                    )
                    for e in events
                )
                # bad deploy: incident service recreated recently, older image available
                if service in containers:
                    info = infos[list(containers).index(service)]
                    if (
                        replaced
                        and info is not None
                        and info.created_at is not None
                        and info.image
                        and started - timedelta(minutes=30) <= info.created_at <= started
                    ):
                        repo = info.image.rsplit(":", 1)[0] if ":" in info.image else info.image
                        try:
                            images = await ctx.docker.images(repo)
                        except Exception:  # noqa: BLE001
                            images = []
                        older = [
                            i
                            for i in images
                            if i.id != info.image_id
                            and i.tag != info.image
                            and (i.created is None or i.created <= info.created_at)
                        ]
                        if older:
                            result["image_changed"] = True
                            result["previous_image"] = older[0].tag
                            lines.append(
                                f"- `{info.name}` was recreated at {info.created_at:%H:%M:%S} "
                                f"from `{info.image}`; previous image `{older[0].tag}`"
                            )
                interesting = [
                    e
                    for e in events
                    if (e.get("Action") or e.get("status") or "").split(":")[0] in CHANGE_EVENTS
                ]
                if interesting:
                    step.evidence.append(
                        Evidence(
                            kind="change",
                            title=f"{len(interesting)} container lifecycle event(s), last 30 min",
                            content="\n".join(_fmt_event(e) for e in interesting[-25:]),
                            source="docker events",
                        )
                    )
            if profile is not None and profile.repository is not None:
                client = _git_client(ctx, profile)
                if client is not None:
                    try:
                        commits = await client.recent_commits(
                            profile.repository.url, profile.repository.default_branch
                        )
                    except Exception as exc:  # noqa: BLE001
                        commits = []
                        log.info("recent commits unavailable: %s", exc)
                    if commits:
                        step.evidence.append(
                            Evidence(
                                kind="change",
                                title=f"Recent commits on {profile.repository.default_branch}",
                                content="\n".join(
                                    f"{c['sha']} {c['date']} {c['author']}: {c['message']}"
                                    for c in commits
                                ),
                                source=profile.repository.url,
                            )
                        )
            if ctx.docker is None:
                step.status = StepStatus.SKIPPED
                lines.append("Docker is not available.")
            step.summary = "\n".join(lines) or "No recent deploys, restarts or state changes."
            if lines and step.evidence == []:
                step.evidence.append(
                    Evidence(kind="change", title="Container state", content="\n".join(lines))
                )
            result["summary"] = step.summary
            return {"changes": result, "evidence_steps": [step.id]}
    except Exception as exc:  # noqa: BLE001
        log.warning("changes agent failed: %s", exc)
        return {"changes": result}


def _fmt_event(e: dict[str, Any]) -> str:
    attrs = (e.get("Actor") or {}).get("Attributes") or {}
    ts = e.get("time")
    when = datetime.fromtimestamp(ts, UTC).strftime("%H:%M:%S") if ts else "?"
    action = e.get("Action") or e.get("status") or "?"
    code = f" exit={attrs['exitCode']}" if "exitCode" in attrs else ""
    return f"{when} {attrs.get('name', '?')} {action}{code}"


# --------------------------------------------------------------------------------------
# knowledge
# --------------------------------------------------------------------------------------


async def knowledge_agent(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    result: dict[str, Any] = {"matches": [], "summary": ""}
    try:
        async with ctx.step(inc["id"], run, "knowledge", "Searching past postmortems") as step:
            triage_out = state.get("triage") or {}
            query = " ".join(
                str(x)
                for x in [
                    inc["alert_name"],
                    inc.get("title"),
                    inc.get("summary"),
                    inc.get("description"),
                    inc.get("service"),
                    triage_out.get("service_type"),
                ]
                if x
            )
            matches = await ctx.knowledge.search(query, limit=3, project=inc.get("project"))
            async with ctx.db.session() as session:
                for m in matches:
                    pm = await session.get(Postmortem, m.postmortem_id)
                    if pm is None:
                        continue
                    result["matches"].append(
                        {
                            "postmortem_id": pm.id,
                            "title": pm.title,
                            "score": m.score,
                            "category": pm.category,
                            "root_cause": pm.root_cause[:500],
                            "resolution": pm.resolution[:500],
                        }
                    )
                    step.evidence.append(
                        Evidence(
                            kind="postmortem",
                            title=f"{pm.title} (score {m.score:.2f})",
                            content=f"Root cause: {pm.root_cause[:300]}\n"
                            f"Resolution: {pm.resolution[:300]}",
                            source=pm.id,
                        )
                    )
            # stored before the step's "completed" event; incident.updated follows it
            await ctx.update_incident(
                inc["id"], publish=False, similar_postmortems=[m.model_dump() for m in matches]
            )
            if result["matches"]:
                top = result["matches"][0]
                step.summary = (
                    f"{len(result['matches'])} similar past incident(s); best match "
                    f"**{top['title']}** (score {top['score']:.2f})."
                )
            else:
                step.summary = "No similar past incidents found."
            result["summary"] = step.summary
            step_id = step.id
        await ctx.publish_incident(inc["id"])
        return {"knowledge": result, "evidence_steps": [step_id]}
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge agent failed: %s", exc)
        return {"knowledge": result}
