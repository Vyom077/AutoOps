"""Dependencies shared by graph nodes, plus helpers that persist + broadcast changes."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from autoops.config import Settings
from autoops.db import (
    ACTIVE_STATUSES,
    ActionStatus,
    AgentStep,
    Database,
    Incident,
    IncidentStatus,
    RemediationAction,
    StepStatus,
    now,
)
from autoops.events import EventBus
from autoops.knowledge.store import KnowledgeBase
from autoops.llm.client import LLM
from autoops.profiles import ProjectProfile
from autoops.projects_store import ProjectStore
from autoops.remediation.executor import Executor
from autoops.schemas import AgentStep as AgentStepOut
from autoops.schemas import Evidence
from autoops.schemas import Incident as IncidentOut
from autoops.schemas import RemediationAction as ActionOut
from autoops.settings_store import RuntimeSettings, SettingsStore
from autoops.tools.docker import DockerAPI
from autoops.tools.git import GitClient
from autoops.tools.health import HealthProber
from autoops.tools.prometheus import PrometheusTool
from autoops.tools.slack import SlackNotifier

log = logging.getLogger(__name__)


@dataclass
class StepHandle:
    id: str
    summary: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    model: str | None = None
    tokens: int | None = None
    status: StepStatus = StepStatus.COMPLETED


@dataclass
class GraphContext:
    env: Settings
    db: Database
    bus: EventBus
    settings_store: SettingsStore
    projects: ProjectStore
    docker: DockerAPI | None
    prometheus: PrometheusTool | None
    prober: HealthProber
    llm: LLM
    knowledge: KnowledgeBase
    executor: Executor
    notifier: SlackNotifier
    git: Callable[[ProjectProfile], GitClient | None]

    @property
    def settings(self) -> RuntimeSettings:
        return self.settings_store.current

    def profile(self, project: str | None) -> ProjectProfile | None:
        return self.projects.get(project) if project else None

    # ---- incidents ----

    async def update_incident(
        self, incident_id: str, *, publish: bool = True, **fields: Any
    ) -> Incident | None:
        async with self.db.session() as session:
            row = await session.get(Incident, incident_id)
            if row is None:
                return None
            for key, value in fields.items():
                setattr(row, key, value)
            row.updated_at = now()
            await session.commit()
        if publish:
            self.bus.publish("incident.updated", IncidentOut.of(row))
        return row

    async def publish_incident(self, incident_id: str) -> None:
        row = await self.get_incident(incident_id)
        if row is not None:
            self.bus.publish("incident.updated", IncidentOut.of(row))

    async def get_incident(self, incident_id: str) -> Incident | None:
        async with self.db.session() as session:
            return await session.get(Incident, incident_id)

    # ---- steps ----

    @asynccontextmanager
    async def step(
        self, incident_id: str, run: int, agent: str, title: str
    ) -> AsyncIterator[StepHandle]:
        row = AgentStep(
            incident_id=incident_id,
            run=run,
            agent=agent,
            title=title,
            status=StepStatus.RUNNING,
            started_at=now(),
        )
        async with self.db.session() as session:
            session.add(row)
            await session.commit()
        self.bus.publish("step.updated", AgentStepOut.of(row))
        handle = StepHandle(row.id)
        try:
            yield handle
        except Exception as exc:
            handle.status = StepStatus.FAILED
            handle.summary = (handle.summary + "\n\n" if handle.summary else "") + (
                f"**Error:** {exc.__class__.__name__}: {exc}"
            )
            await self._finish_step(row.id, handle)
            raise
        await self._finish_step(row.id, handle)

    async def _finish_step(self, step_id: str, handle: StepHandle) -> None:
        async with self.db.session() as session:
            row = await session.get(AgentStep, step_id)
            if row is None:
                return
            row.status = handle.status
            row.finished_at = now()
            row.summary = handle.summary
            row.evidence = [e.to_json() for e in handle.evidence]
            row.model = handle.model
            row.tokens = handle.tokens
            await session.commit()
        self.bus.publish("step.updated", AgentStepOut.of(row))

    # ---- actions ----

    async def add_action(self, row: RemediationAction) -> RemediationAction:
        async with self.db.session() as session:
            session.add(row)
            await session.commit()
        self.bus.publish("action.updated", ActionOut.of(row))
        return row

    async def update_action(self, action_id: str, **fields: Any) -> RemediationAction | None:
        async with self.db.session() as session:
            row = await session.get(RemediationAction, action_id)
            if row is None:
                return None
            for key, value in fields.items():
                setattr(row, key, value)
            await session.commit()
        self.bus.publish("action.updated", ActionOut.of(row))
        return row

    async def get_action(self, action_id: str) -> RemediationAction | None:
        async with self.db.session() as session:
            return await session.get(RemediationAction, action_id)

    async def recent_sibling_fix(
        self, incident_id: str, project: str | None, action: str, target: str, minutes: int = 5
    ) -> RemediationAction | None:
        """A successful `action` on `target` executed for ANOTHER incident of the same project
        in the last `minutes` (one root cause often fires several alerts)."""
        if not project:
            return None
        since = now() - timedelta(minutes=minutes)
        async with self.db.session() as session:
            stmt = (
                select(RemediationAction)
                .join(Incident, Incident.id == RemediationAction.incident_id)
                .where(
                    Incident.project == project,
                    RemediationAction.incident_id != incident_id,
                    RemediationAction.action == action,
                    RemediationAction.target == target,
                    RemediationAction.status == ActionStatus.SUCCEEDED,
                    RemediationAction.executed_at >= since,
                )
                .order_by(RemediationAction.executed_at.desc())
                .limit(1)
            )
            return (await session.execute(stmt)).scalar_one_or_none()

    async def open_fix_pr(
        self, incident_id: str, project: str | None, service: str | None, signature: str
    ) -> str | None:
        """URL of a still-open fix PR / MR that another incident of this project opened for the
        same bug (same service, exception type and file), so a second one is not opened."""
        if not project or not service:
            return None
        live = (*ACTIVE_STATUSES, IncidentStatus.ESCALATED)
        async with self.db.session() as session:
            stmt = select(Incident).where(
                Incident.project == project,
                Incident.service == service,
                Incident.id != incident_id,
                Incident.status.in_(live),
            )
            for other in (await session.execute(stmt)).scalars():
                labels = other.labels or {}
                if (
                    labels.get("pr_signature") == signature
                    and labels.get("pull_request")
                    and labels.get("pr_state") not in ("closed", "merged")
                ):
                    return str(labels["pull_request"])
        return None

    async def auto_actions_last_hour(self) -> int:
        since = now() - timedelta(hours=1)
        async with self.db.session() as session:
            stmt = select(func.count(RemediationAction.id)).where(
                RemediationAction.decided_by == "autoops",
                RemediationAction.decided_at >= since,
                RemediationAction.status.not_in([ActionStatus.REJECTED]),
            )
            return int((await session.execute(stmt)).scalar_one())
