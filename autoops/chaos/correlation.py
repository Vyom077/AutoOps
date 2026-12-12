"""Tag incidents caused by a chaos run (labels `scenario` + `chaos_run_id`)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.db import ChaosRun, Incident, now

CORRELATION_WINDOW = timedelta(minutes=10)


async def correlate_chaos(session: AsyncSession, incident: Incident) -> ChaosRun | None:
    """Link a newly created incident to the latest chaos run on its project (<= 10 min ago).

    Call after the incident has an id; changes are committed with the caller's session.
    """
    if not incident.project:
        return None
    stmt = (
        select(ChaosRun)
        .where(
            ChaosRun.project == incident.project,
            ChaosRun.kind == "inject",
            ChaosRun.started_at >= now() - CORRELATION_WINDOW,
        )
        .order_by(ChaosRun.started_at.desc())
        .limit(1)
    )
    run = (await session.execute(stmt)).scalar_one_or_none()
    if run is None:
        return None
    incident.labels = {**(incident.labels or {}), "scenario": run.scenario, "chaos_run_id": run.id}
    if incident.id not in (run.incident_ids or []):
        run.incident_ids = [*(run.incident_ids or []), incident.id]
    return run
