from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.api.deps import get_session
from autoops.db import AuditEntry
from autoops.schemas import AuditOut

router = APIRouter(tags=["audit"])


@router.get("/audit", response_model=list[AuditOut])
async def list_audit(
    session: AsyncSession = Depends(get_session),
    limit: int = Query(100, ge=1, le=1000),
    incident_id: str | None = None,
) -> list[AuditOut]:
    stmt = select(AuditEntry).order_by(AuditEntry.at.desc()).limit(limit)
    if incident_id:
        stmt = stmt.where(AuditEntry.incident_id == incident_id)
    return [AuditOut.of(row) for row in (await session.execute(stmt)).scalars()]
