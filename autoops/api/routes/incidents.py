from __future__ import annotations

import asyncio
import hashlib
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.agents.postmortem import write_postmortem
from autoops.alerts import parse_severity
from autoops.api.deps import get_services, get_session
from autoops.audit import add_audit
from autoops.chaos.correlation import correlate_chaos
from autoops.db import (
    ACTIVE_STATUSES,
    ActionStatus,
    AgentStep,
    Incident,
    IncidentStatus,
    RemediationAction,
    new_id,
    now,
)
from autoops.incidents import close_pending_actions
from autoops.schemas import RCA, IncidentDetail, ManualIncidentIn, NoteIn, PostmortemMatch
from autoops.schemas import AgentStep as AgentStepOut
from autoops.schemas import Incident as IncidentOut
from autoops.schemas import RemediationAction as ActionOut
from autoops.services import Services

router = APIRouter(prefix="/incidents", tags=["incidents"])
log = logging.getLogger(__name__)
_background: set[asyncio.Task[object]] = set()


def _spawn(coro: object) -> None:
    task = asyncio.create_task(coro)  # type: ignore[arg-type]
    _background.add(task)
    task.add_done_callback(_background.discard)


async def load_detail(session: AsyncSession, incident: Incident) -> IncidentDetail:
    """Detail of the LATEST investigation run only (see docs/API.md, re-investigation)."""
    run = max(incident.run_count or 0, 1)
    steps = list(
        (
            await session.execute(
                select(AgentStep)
                .where(AgentStep.incident_id == incident.id, AgentStep.run == run)
                .order_by(AgentStep.created_at)
            )
        ).scalars()
    )
    steps.sort(key=lambda s: (s.started_at or s.created_at, s.created_at))
    actions = list(
        (
            await session.execute(
                select(RemediationAction)
                .where(RemediationAction.incident_id == incident.id, RemediationAction.run == run)
                .order_by(RemediationAction.created_at)
            )
        ).scalars()
    )
    rca = None
    if incident.rca:
        try:
            rca = RCA.model_validate(incident.rca)
        except ValueError:
            rca = None
    similar = []
    for item in incident.similar_postmortems or []:
        try:
            similar.append(PostmortemMatch.model_validate(item))
        except ValueError:
            continue
    return IncidentDetail(
        **IncidentOut.of(incident).model_dump(),
        steps=[AgentStepOut.of(s) for s in steps],
        rca=rca,
        actions=[ActionOut.of(a) for a in actions],
        similar_postmortems=similar,
        postmortem_id=incident.postmortem_id,
    )


def expand_statuses(value: str) -> list[str]:
    """Comma-separated statuses; `active` expands to every non-final status."""
    out: list[str] = []
    for item in (v.strip() for v in value.split(",")):
        if item == "active":
            out += [s.value for s in ACTIVE_STATUSES]
        elif item:
            out.append(item)
    return out


async def _get_incident(session: AsyncSession, incident_id: str) -> Incident:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "incident not found")
    return incident


@router.get("", response_model=list[IncidentOut])
async def list_incidents(
    session: AsyncSession = Depends(get_session),
    status: str | None = None,
    project: str | None = None,
    severity: str | None = None,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[IncidentOut]:
    stmt = select(Incident).order_by(Incident.created_at.desc()).limit(limit).offset(offset)
    if status:
        stmt = stmt.where(Incident.status.in_(expand_statuses(status)))
    if project:
        stmt = stmt.where(Incident.project == project)
    if severity:
        stmt = stmt.where(Incident.severity.in_(severity.split(",")))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                Incident.title.ilike(like),
                Incident.alert_name.ilike(like),
                Incident.summary.ilike(like),
                Incident.service.ilike(like),
            )
        )
    return [IncidentOut.of(row) for row in (await session.execute(stmt)).scalars()]


@router.post("/manual", response_model=IncidentOut)
async def create_manual(
    body: ManualIncidentIn,
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> IncidentOut:
    if body.project and services.projects.get(body.project) is None:
        raise HTTPException(404, f"unknown project '{body.project}'")
    target = "/".join(p for p in (body.project, body.service) if p)
    started = now()
    incident = Incident(
        id=new_id(),
        fingerprint=hashlib.sha256(f"manual|{body.title}|{started}".encode()).hexdigest()[:16],
        title=f"[{target}] {body.title}" if target else body.title,
        alert_name="ManualIncident",
        project=body.project,
        service=body.service,
        severity=parse_severity(body.severity),
        status=IncidentStatus.OPEN,
        source="manual",
        summary=body.title,
        description=body.description,
        labels={k: v for k, v in {"project": body.project, "service": body.service}.items() if v},
        annotations={},
        started_at=started,
        similar_postmortems=[],
        run_count=0,
    )
    session.add(incident)
    await correlate_chaos(session, incident)
    add_audit(session, "user", "incident_created", target, f"manual: {body.title}", incident.id)
    await session.commit()
    out = IncidentOut.of(incident)
    services.bus.publish("incident.created", out)
    assert services.runner is not None
    await services.runner.start(incident.id)
    return out


@router.get("/{incident_id}", response_model=IncidentDetail)
async def get_incident(
    incident_id: str, session: AsyncSession = Depends(get_session)
) -> IncidentDetail:
    return await load_detail(session, await _get_incident(session, incident_id))


@router.post("/{incident_id}/investigate", response_model=IncidentDetail)
async def investigate(
    incident_id: str,
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> IncidentDetail:
    assert services.runner is not None
    incident = await _get_incident(session, incident_id)
    await services.runner.cancel(incident_id)
    closed = await close_pending_actions(
        session, incident_id, "superseded by a new investigation", "user"
    )
    incident.status = IncidentStatus.OPEN
    incident.resolved_at = None
    incident.resolved_by = None
    incident.source_resolved_at = None
    incident.updated_at = now()
    add_audit(
        session, "user", "investigate", incident.alert_name, "re-run agent graph", incident_id
    )
    await session.commit()
    for action in closed:
        services.bus.publish("action.updated", ActionOut.of(action))
    services.bus.publish("incident.updated", IncidentOut.of(incident))
    await services.runner.start(incident_id)
    await session.refresh(incident)
    return await load_detail(session, incident)


async def _close(
    services: Services,
    session: AsyncSession,
    incident_id: str,
    status: IncidentStatus,
    note: str | None,
) -> Incident:
    assert services.runner is not None
    incident = await _get_incident(session, incident_id)
    await services.runner.cancel(incident_id)
    reason = f"incident {status.value} by a human" + (f": {note}" if note else "")
    closed = await close_pending_actions(session, incident_id, reason, "user")
    incident.status = status
    incident.updated_at = now()
    if status == IncidentStatus.RESOLVED:
        incident.resolved_at = now()
        incident.resolved_by = "human"
    add_audit(
        session,
        "user",
        "resolve" if status == IncidentStatus.RESOLVED else "escalate",
        incident.alert_name,
        note or "",
        incident_id,
    )
    await session.commit()
    for action in closed:
        services.bus.publish("action.updated", ActionOut.of(action))
    services.bus.publish("incident.updated", IncidentOut.of(incident))
    return incident


@router.post("/{incident_id}/resolve", response_model=IncidentOut)
async def resolve(
    incident_id: str,
    body: NoteIn | None = None,
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> IncidentOut:
    note = body.note if body else None
    incident = await _close(services, session, incident_id, IncidentStatus.RESOLVED, note)
    _spawn(
        services.notifier.notify(
            f":white_check_mark: Resolved by a human: {incident.title}", incident_id
        )
    )
    if not incident.postmortem_id:
        assert services.ctx is not None
        _spawn(_postmortem_safe(services, incident_id))
    return IncidentOut.of(incident)


async def _postmortem_safe(services: Services, incident_id: str) -> None:
    try:
        assert services.ctx is not None
        await write_postmortem(services.ctx, incident_id)
    except Exception:
        log.exception("postmortem for %s failed", incident_id)


class PRCheckIn(BaseModel):
    deployed: bool = False  # the human confirms the merged fix is deployed


class PRCheckOut(BaseModel):
    pr_state: str  # open | merged | closed | unknown
    resolved: bool
    detail: str


@router.post("/{incident_id}/check-pr", response_model=PRCheckOut)
async def check_pr(
    incident_id: str,
    body: PRCheckIn | None = None,
    services: Services = Depends(get_services),
) -> PRCheckOut:
    """Look up the incident's fix pull request now (the watcher also does this every minute):
    when it is merged and the service has recovered, the incident is resolved."""
    assert services.pr_watcher is not None
    try:
        result = await services.pr_watcher.check(incident_id, deployed=bool(body and body.deployed))
    except LookupError:
        raise HTTPException(404, "incident not found") from None
    return PRCheckOut(pr_state=result.state, resolved=result.resolved, detail=result.detail)


@router.post("/{incident_id}/escalate", response_model=IncidentOut)
async def escalate(
    incident_id: str,
    body: NoteIn | None = None,
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> IncidentOut:
    note = body.note if body else None
    incident = await _close(services, session, incident_id, IncidentStatus.ESCALATED, note)
    _spawn(
        services.notifier.notify(
            f":rotating_light: Escalated by a human: {incident.title}"
            + (f" — {note}" if note else ""),
            incident_id,
        )
    )
    return IncidentOut.of(incident)


async def _decide(
    services: Services,
    session: AsyncSession,
    incident_id: str,
    action_id: str,
    approved: bool,
    note: str | None,
) -> ActionOut:
    assert services.runner is not None
    incident = await _get_incident(session, incident_id)
    action = await session.get(RemediationAction, action_id)
    if action is None or action.incident_id != incident_id:
        raise HTTPException(404, "action not found")
    if action.status != ActionStatus.AWAITING_APPROVAL:
        raise HTTPException(409, f"action is {action.status}, not awaiting approval")
    if incident.status not in ACTIVE_STATUSES:
        raise HTTPException(409, f"incident is {incident.status}")
    action.status = ActionStatus.APPROVED if approved else ActionStatus.REJECTED
    action.decided_by = "user"
    action.decided_at = now()
    if not approved:
        action.result = "rejected by a human" + (f": {note}" if note else "")
    add_audit(
        session,
        "user",
        "approve" if approved else "reject",
        f"{action.action}:{action.target}",
        note or "",
        incident_id,
    )
    await session.commit()
    out = ActionOut.of(action)
    services.bus.publish("action.updated", out)
    await services.runner.resume(
        incident_id, action_id, {"approved": approved, "by": "user", "note": note}
    )
    return out


@router.post("/{incident_id}/actions/{action_id}/approve", response_model=ActionOut)
async def approve(
    incident_id: str,
    action_id: str,
    body: NoteIn | None = None,
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> ActionOut:
    return await _decide(
        services, session, incident_id, action_id, True, body.note if body else None
    )


@router.post("/{incident_id}/actions/{action_id}/reject", response_model=ActionOut)
async def reject(
    incident_id: str,
    action_id: str,
    body: NoteIn | None = None,
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> ActionOut:
    return await _decide(
        services, session, incident_id, action_id, False, body.note if body else None
    )
