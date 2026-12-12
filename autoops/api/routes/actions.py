from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.api.deps import get_session
from autoops.db import Incident, RemediationAction
from autoops.schemas import RemediationAction as ActionOut

router = APIRouter(tags=["incidents"])


class ActionWithIncident(ActionOut):
    incident_title: str
    incident_severity: str
    project: str | None
    service: str | None


@router.get("/actions", response_model=list[ActionWithIncident])
async def list_actions(
    status: str | None = None,
    project: str | None = None,
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
) -> list[ActionWithIncident]:
    """Remediation actions across incidents (e.g. the approval inbox), newest first."""
    stmt = (
        select(RemediationAction, Incident)
        .join(Incident, Incident.id == RemediationAction.incident_id)
        .order_by(RemediationAction.created_at.desc())
        .limit(limit)
    )
    if status:
        stmt = stmt.where(
            RemediationAction.status.in_([v.strip() for v in status.split(",") if v.strip()])
        )
    if project:
        stmt = stmt.where(Incident.project == project)
    return [
        ActionWithIncident(
            **ActionOut.of(action).model_dump(),
            incident_title=incident.title,
            incident_severity=incident.severity,
            project=incident.project,
            service=incident.service,
        )
        for action, incident in (await session.execute(stmt)).all()
    ]
