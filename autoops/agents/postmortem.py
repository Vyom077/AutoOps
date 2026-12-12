"""Postmortem writer: turns a resolved incident into a knowledge-base entry (learning loop)."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select

from autoops.audit import audit
from autoops.db import ActionStatus, AgentStep, Incident, IncidentStatus, RemediationAction, now
from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.knowledge.markdown import normalize_category
from autoops.schemas import Evidence, PostmortemIn

log = logging.getLogger(__name__)

PM_SYSTEM = """You write concise blameless postmortems for an SRE knowledge base. Use the
incident data given. symptoms: what was observed (alerts, errors, metrics). root_cause: the
technical cause. resolution: what fixed it and how it was verified. Keep each section to a
few markdown lines. tags: 3-6 lowercase keywords."""


class PostmortemDraft(BaseModel):
    title: str
    symptoms: str
    root_cause: str
    resolution: str
    tags: list[str]


async def _gather(ctx: GraphContext, incident_id: str) -> tuple[Incident, list[Any], list[Any]]:
    async with ctx.db.session() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None
        steps = list(
            (
                await session.execute(
                    select(AgentStep)
                    .where(AgentStep.incident_id == incident_id)
                    .order_by(AgentStep.created_at)
                )
            ).scalars()
        )
        actions = list(
            (
                await session.execute(
                    select(RemediationAction)
                    .where(RemediationAction.incident_id == incident_id)
                    .order_by(RemediationAction.created_at)
                )
            ).scalars()
        )
    return incident, steps, actions


def _fallback_draft(incident: Incident, steps: list[Any], actions: list[Any]) -> PostmortemDraft:
    rca = incident.rca or {}
    symptoms = [f"- Alert **{incident.alert_name}** ({incident.severity}): {incident.summary}"]
    for s in steps:
        if s.agent in ("logs", "metrics", "changes") and s.summary:
            symptoms.append(f"- {s.title}: {s.summary.splitlines()[0]}")
    done = [a for a in actions if a.status == ActionStatus.SUCCEEDED]
    failed = [a for a in actions if a.status in (ActionStatus.FAILED, ActionStatus.ROLLED_BACK)]
    resolution = [
        f"- `{a.action}` on `{a.target}`: {(a.result or '').splitlines()[0]}" for a in done
    ]
    resolution += [f"- (did not help) `{a.action}` on `{a.target}`" for a in failed]
    if incident.resolved_by == "human":
        resolution.append("- Resolved manually by an operator.")
    elif incident.resolved_by == "source":
        resolution.append("- The alert cleared on its own / at the source.")
    else:
        resolution.append("- Recovery verified by AutoOps (health checks + alert recheck).")
    tags = [t for t in [incident.service, rca.get("category"), incident.alert_name.lower()] if t]
    return PostmortemDraft(
        title=f"{incident.alert_name} on {incident.project or '?'}/{incident.service or '?'}",
        symptoms="\n".join(symptoms),
        root_cause=(rca.get("root_cause") or "Unknown.")
        + ("\n\n" + rca["explanation"] if rca.get("explanation") else ""),
        resolution="\n".join(resolution),
        tags=tags,
    )


async def write_postmortem(ctx: GraphContext, incident_id: str, run: int | None = None) -> str:
    """Create the postmortem for a resolved incident. Returns its id."""
    incident, steps, actions = await _gather(ctx, incident_id)
    if incident.postmortem_id:
        return incident.postmortem_id
    draft = _fallback_draft(incident, steps, actions)
    model: str | None = None
    tokens: int | None = None
    if ctx.llm.online:
        user = (
            f"Incident: {incident.title}\nAlert: {incident.alert_name}\n"
            f"Project/service: {incident.project}/{incident.service}\n"
            f"RCA: {incident.rca}\n\nTimeline:\n"
            + "\n".join(f"- [{s.agent}] {s.title}: {s.summary}" for s in steps)
            + "\n\nActions:\n"
            + "\n".join(f"- {a.action} on {a.target}: {a.status} {a.result}" for a in actions)
        )
        result = await ctx.llm.structured("fast", PM_SYSTEM, user[:14000], PostmortemDraft)
        if result is not None:
            draft, model, tokens = result.value, result.model, result.tokens
    timeline = [
        f"{incident.started_at:%Y-%m-%d %H:%M:%S} alert {incident.alert_name} started",
        *(
            f"{s.started_at:%H:%M:%S} [{s.agent}] {s.title}"
            for s in steps
            if s.started_at is not None
        ),
    ]
    if incident.resolved_at:
        timeline.append(f"{incident.resolved_at:%H:%M:%S} resolved by {incident.resolved_by}")
    category = normalize_category((incident.rca or {}).get("category"))
    run = run or incident.run_count or 1
    async with ctx.step(incident_id, run, "postmortem", "Writing the postmortem") as step:
        pm = await ctx.knowledge.create(
            PostmortemIn(
                title=draft.title,
                project=incident.project,
                service=incident.service,
                category=category,  # type: ignore[arg-type]
                symptoms=draft.symptoms,
                root_cause=draft.root_cause,
                resolution=draft.resolution,
                tags=[t.lower() for t in draft.tags][:8],
            ),
            source="generated",
            incident_id=incident_id,
            markdown_extra={"timeline": timeline},
        )
        step.model, step.tokens = model, tokens
        step.summary = f"Postmortem **{pm.title}** saved and embedded for future matching."
        step.evidence.append(
            Evidence(kind="postmortem", title=pm.title, content=pm.markdown[:2000], source=pm.id)
        )
    await ctx.update_incident(incident_id, postmortem_id=pm.id)
    return pm.id


async def resolve_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    current = await ctx.get_incident(inc["id"])
    if current is not None and current.status not in (IncidentStatus.RESOLVED,):
        await ctx.update_incident(
            inc["id"], status=IncidentStatus.RESOLVED, resolved_at=now(), resolved_by="autoops"
        )
    # Fallback actions that were never needed are closed so nothing looks pending.
    async with ctx.db.session() as session:
        leftover = (
            await session.execute(
                select(RemediationAction.id).where(
                    RemediationAction.incident_id == inc["id"],
                    RemediationAction.status == ActionStatus.PROPOSED,
                )
            )
        ).scalars()
        leftover_ids = list(leftover)
    for action_id in leftover_ids:
        await ctx.update_action(
            action_id,
            status=ActionStatus.REJECTED,
            result="not needed: incident recovered",
            decided_by="autoops",
            decided_at=now(),
        )
    await audit(
        ctx.db, "autoops", "resolve", inc.get("project") or "", "verified recovery", inc["id"]
    )
    try:
        await write_postmortem(ctx, inc["id"], state.get("run"))
    except Exception as exc:  # noqa: BLE001
        log.exception("postmortem writer failed: %s", exc)
    mttr = ""
    current = await ctx.get_incident(inc["id"])
    if current is not None and current.resolved_at is not None:
        mttr = f" in {(current.resolved_at - current.started_at).total_seconds():.0f} s"
    await ctx.notifier.notify(
        f":white_check_mark: *Resolved by AutoOps*{mttr}: {inc['title']}", inc["id"]
    )
    return {"outcome": "resolved"}
