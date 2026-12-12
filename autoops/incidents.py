"""Turn alerts into incidents: create new ones, group repeats, close on resolve, and start
the investigation graph for every new incident."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.alerts import Alert, AlertStatus
from autoops.audit import add_audit
from autoops.chaos.correlation import correlate_chaos
from autoops.db import (
    ACTIVE_STATUSES,
    PENDING_ACTION_STATUSES,
    ActionStatus,
    Database,
    Incident,
    IncidentStatus,
    RemediationAction,
    now,
)
from autoops.events import EventBus
from autoops.profiles import ProfileRegistry
from autoops.schemas import Incident as IncidentOut
from autoops.schemas import RemediationAction as ActionOut

log = logging.getLogger(__name__)

# While AutoOps is acting, a "resolved" from the source is recorded but the verifier decides.
_IN_REMEDIATION = (IncidentStatus.REMEDIATING, IncidentStatus.VERIFYING)


@dataclass
class IngestResult:
    incident: Incident | None
    action: str  # created | grouped | resolved | ignored


async def find_active(session: AsyncSession, fingerprint: str) -> Incident | None:
    stmt = (
        select(Incident)
        .where(Incident.fingerprint == fingerprint, Incident.status.in_(ACTIVE_STATUSES))
        .order_by(Incident.created_at.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def close_pending_actions(
    session: AsyncSession, incident_id: str, reason: str, decided_by: str = "system"
) -> list[RemediationAction]:
    stmt = select(RemediationAction).where(
        RemediationAction.incident_id == incident_id,
        RemediationAction.status.in_(PENDING_ACTION_STATUSES),
    )
    rows = list((await session.execute(stmt)).scalars())
    for row in rows:
        row.status = ActionStatus.REJECTED
        row.result = reason
        row.decided_by = decided_by
        row.decided_at = now()
    return rows


async def ingest(session: AsyncSession, alert: Alert) -> IngestResult:
    existing = await find_active(session, alert.fingerprint)

    if alert.status == AlertStatus.RESOLVED:
        if existing is None:
            return IngestResult(None, "ignored")
        if existing.status in _IN_REMEDIATION:
            existing.source_resolved_at = now()
            return IngestResult(existing, "resolved")
        # Errors stopping is not a fix for a code bug: keep the incident open while a pull
        # request is waiting for a human; the PR watcher resolves it after merge + deploy.
        pr_wait = (
            await session.execute(
                select(RemediationAction.id)
                .where(
                    RemediationAction.incident_id == existing.id,
                    RemediationAction.action == "open_pull_request",
                    RemediationAction.status.in_(PENDING_ACTION_STATUSES),
                )
                .limit(1)
            )
        ).first()
        if pr_wait:
            existing.source_resolved_at = now()
            return IngestResult(existing, "resolved")
        existing.status = IncidentStatus.RESOLVED
        existing.resolved_at = now()
        existing.resolved_by = "source"
        existing.source_resolved_at = existing.resolved_at
        await close_pending_actions(session, existing.id, "incident resolved at the alert source")
        return IngestResult(existing, "resolved")

    if existing is not None:
        existing.alert_count += 1
        existing.labels = {**existing.labels, **alert.labels}
        existing.updated_at = now()
        return IngestResult(existing, "grouped")

    incident = Incident(
        fingerprint=alert.fingerprint,
        title=alert.title,
        alert_name=alert.name,
        project=alert.project,
        service=alert.service,
        severity=alert.severity,
        status=IncidentStatus.OPEN,
        source=alert.source,
        summary=alert.summary,
        description=alert.description,
        labels=alert.labels,
        annotations=alert.annotations,
        started_at=alert.starts_at,
        similar_postmortems=[],
        run_count=0,
    )
    session.add(incident)
    return IngestResult(incident, "created")


class IncidentService:
    """Ingestion entry point used by webhooks, the Docker events watcher and manual incidents."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        registry: Callable[[], ProfileRegistry],
        start_investigation: Callable[[str], Awaitable[None]],
    ):
        self.db = db
        self.bus = bus
        self._registry = registry
        self._start = start_investigation

    async def ingest_alerts(
        self, alerts: list[Alert], group_only: bool = False
    ) -> list[IngestResult]:
        """Ingest alerts. `group_only`: only add to an already-open incident (dedupe window)."""
        results: list[IngestResult] = []
        created: list[str] = []
        published: list[tuple[str, Incident]] = []
        closed_actions: list[RemediationAction] = []
        registry = self._registry()
        async with self.db.session() as session:
            for alert in alerts:
                profile = registry.get(alert.project)
                if profile is not None and not profile.enabled:
                    results.append(IngestResult(None, "ignored"))
                    log.info("alert %s ignored: project %s disabled", alert.name, alert.project)
                    continue
                if group_only and await find_active(session, alert.fingerprint) is None:
                    results.append(IngestResult(None, "ignored"))
                    continue
                result = await ingest(session, alert)
                await session.flush()
                results.append(result)
                log.info(
                    "alert %s (%s/%s) -> %s",
                    alert.name,
                    alert.project,
                    alert.service,
                    result.action,
                )
                if result.incident is None:
                    continue
                inc = result.incident
                if result.action == "created":
                    created.append(inc.id)
                    await correlate_chaos(session, inc)
                    add_audit(
                        session,
                        "system",
                        "incident_created",
                        f"{alert.project or '-'}/{alert.service or '-'}",
                        f"{alert.name} via {alert.source}",
                        inc.id,
                    )
                    published.append(("incident.created", inc))
                else:
                    if result.action == "grouped":
                        # the failure landed in an already-open incident: link the run to it
                        await correlate_chaos(session, inc)
                    if result.action == "resolved" and inc.status == IncidentStatus.RESOLVED:
                        add_audit(
                            session, "system", "incident_resolved", alert.name, "source", inc.id
                        )
                        closed_actions += list(
                            (
                                await session.execute(
                                    select(RemediationAction).where(
                                        RemediationAction.incident_id == inc.id,
                                        RemediationAction.decided_by == "system",
                                        RemediationAction.status == ActionStatus.REJECTED,
                                    )
                                )
                            ).scalars()
                        )
                    published.append(("incident.updated", inc))
            await session.commit()
        for event, inc in published:
            self.bus.publish(event, IncidentOut.of(inc))
        for action in closed_actions:
            self.bus.publish("action.updated", ActionOut.of(action))
        for incident_id in created:
            await self._start(incident_id)
        return results
