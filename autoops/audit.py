"""Append-only audit log of everything AutoOps (or a user) did."""

from __future__ import annotations

import logging
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from autoops.db import AuditEntry, Database

Actor = Literal["autoops", "user", "system"]
log = logging.getLogger(__name__)


def add_audit(
    session: AsyncSession,
    actor: Actor,
    action: str,
    target: str = "",
    detail: str = "",
    incident_id: str | None = None,
) -> AuditEntry:
    entry = AuditEntry(
        actor=actor, action=action, target=target, detail=detail, incident_id=incident_id
    )
    session.add(entry)
    log.info("audit %s %s %s %s", actor, action, target, detail[:200])
    return entry


async def audit(
    db: Database,
    actor: Actor,
    action: str,
    target: str = "",
    detail: str = "",
    incident_id: str | None = None,
) -> None:
    async with db.session() as session:
        add_audit(session, actor, action, target, detail, incident_id)
        await session.commit()
