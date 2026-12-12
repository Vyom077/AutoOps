from __future__ import annotations

import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.api.deps import get_session
from autoops.db import (
    ACTIVE_STATUSES,
    ActionStatus,
    Incident,
    IncidentStatus,
    RemediationAction,
    now,
)

router = APIRouter(tags=["stats"])
BASELINE_MINUTES = 25.0


def _mttr(row: Incident) -> float | None:
    if row.resolved_at is None or row.started_at is None:
        return None
    return max(0.0, (row.resolved_at - row.started_at).total_seconds())


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def _bucket(ts: datetime, hourly: bool) -> datetime:
    ts = ts.astimezone(UTC)
    if hourly:
        return ts.replace(minute=0, second=0, microsecond=0)
    return ts.replace(hour=0, minute=0, second=0, microsecond=0)


def _timeseries(
    days: int, created: list[Incident], resolved: list[Incident]
) -> list[dict[str, Any]]:
    """Daily points (`date` = YYYY-MM-DD); with days=1, 24 hourly points
    (`date` = ISO hour, e.g. 2026-11-02T10:00:00Z)."""
    hourly = days == 1
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    count = 24 if hourly else days
    last = _bucket(now(), hourly)
    points = []
    for i in range(count - 1, -1, -1):
        bucket = last - step * i
        b_resolved = [
            r for r in resolved if r.resolved_at and _bucket(r.resolved_at, hourly) == bucket
        ]
        points.append(
            {
                "date": bucket.strftime("%Y-%m-%dT%H:00:00Z")
                if hourly
                else bucket.date().isoformat(),
                "incidents": sum(1 for r in created if _bucket(r.created_at, hourly) == bucket),
                "resolved": len(b_resolved),
                "mttr_seconds_avg": _avg([m for m in map(_mttr, b_resolved) if m is not None]),
            }
        )
    return points


@router.get("/stats")
async def get_stats(
    days: int = Query(7, ge=1, le=365), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    since = now() - timedelta(days=days)
    open_count = (
        await session.execute(
            select(func.count(Incident.id)).where(Incident.status.in_(ACTIVE_STATUSES))
        )
    ).scalar_one()
    rows = list(
        (
            await session.execute(
                select(Incident).where(
                    or_(Incident.created_at >= since, Incident.resolved_at >= since)
                )
            )
        ).scalars()
    )
    created = [r for r in rows if r.created_at >= since]
    resolved = [
        r
        for r in rows
        if r.status == IncidentStatus.RESOLVED
        and r.resolved_at is not None
        and r.resolved_at >= since
    ]
    mttrs = [m for m in (_mttr(r) for r in resolved) if m is not None]
    by_autoops = [r for r in resolved if r.resolved_by == "autoops"]
    by_severity = {"critical": 0, "warning": 0, "info": 0}
    by_category: dict[str, int] = {}
    for r in created:
        by_severity[r.severity] = by_severity.get(r.severity, 0) + 1
        category = (r.rca or {}).get("category")
        if category:
            by_category[category] = by_category.get(category, 0) + 1
    action_rows = list(
        (
            await session.execute(
                select(RemediationAction.status).where(RemediationAction.executed_at >= since)
            )
        ).scalars()
    )
    executed = [s for s in action_rows if s != ActionStatus.EXECUTING]
    failed = [s for s in executed if s in (ActionStatus.FAILED, ActionStatus.ROLLED_BACK)]
    timeseries = _timeseries(days, created, resolved)
    saved = sum(max(0.0, BASELINE_MINUTES - (m or 0) / 60) for m in (_mttr(r) for r in by_autoops))
    return {
        "open_incidents": int(open_count),
        "resolved_incidents": len(resolved),
        "mttr_seconds_avg": _avg(mttrs),
        "mttr_seconds_p50": round(statistics.median(mttrs), 1) if mttrs else None,
        "autonomy_rate": round(len(by_autoops) / len(resolved), 3) if resolved else 0.0,
        "actions_executed": len(executed),
        "actions_failed": len(failed),
        "by_severity": by_severity,
        "by_category": by_category,
        "timeseries": timeseries,
        "estimated_minutes_saved": round(saved, 1),
    }
