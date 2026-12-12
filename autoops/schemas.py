"""API models: the exact shapes from docs/API.md, plus converters from ORM rows."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from autoops import db

Severity = Literal["critical", "warning", "info"]
Category = Literal[
    "crash",
    "resource_exhaustion",
    "dependency_down",
    "bad_deploy",
    "config",
    "code_bug",
    "data_corruption",
    "network",
    "unknown",
]
CATEGORIES: tuple[str, ...] = Category.__args__  # type: ignore[attr-defined]
AgentName = Literal[
    "triage",
    "logs",
    "metrics",
    "changes",
    "knowledge",
    "rca",
    "planner",
    "policy",
    "executor",
    "verifier",
    "postmortem",
]
EvidenceKind = Literal["log", "metric", "event", "change", "postmortem", "health"]


class Evidence(BaseModel):
    kind: EvidenceKind
    title: str
    content: str = ""
    data: list[dict[str, Any]] | None = None  # [{t, v}]
    source: str | None = None

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class Incident(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    alert_name: str
    project: str | None
    service: str | None
    severity: str
    status: str
    source: str
    summary: str
    description: str
    labels: dict[str, Any]
    annotations: dict[str, Any]
    alert_count: int
    started_at: datetime
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    mttr_seconds: float | None
    resolved_by: str | None

    @classmethod
    def of(cls, row: db.Incident) -> Incident:
        mttr = None
        if row.resolved_at is not None and row.started_at is not None:
            mttr = max(0.0, (row.resolved_at - row.started_at).total_seconds())
        return cls(
            id=row.id,
            title=row.title,
            alert_name=row.alert_name,
            project=row.project,
            service=row.service,
            severity=row.severity,
            status=row.status,
            source=row.source,
            summary=row.summary or "",
            description=row.description or "",
            labels=row.labels or {},
            annotations=row.annotations or {},
            alert_count=row.alert_count or 1,
            started_at=row.started_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            resolved_at=row.resolved_at,
            mttr_seconds=mttr,
            resolved_by=row.resolved_by,
        )


class AgentStep(BaseModel):
    id: str
    incident_id: str
    agent: str
    title: str
    status: str
    started_at: datetime | None
    finished_at: datetime | None
    summary: str
    evidence: list[dict[str, Any]]
    model: str | None
    tokens: int | None
    run: int = 1

    @classmethod
    def of(cls, row: db.AgentStep) -> AgentStep:
        return cls(
            id=row.id,
            incident_id=row.incident_id,
            agent=row.agent,
            title=row.title,
            status=row.status,
            started_at=row.started_at,
            finished_at=row.finished_at,
            summary=row.summary or "",
            evidence=row.evidence or [],
            model=row.model,
            tokens=row.tokens,
            run=row.run or 1,
        )


class RCA(BaseModel):
    root_cause: str
    explanation: str
    confidence: float = Field(ge=0, le=1)
    category: Category
    affected_services: list[str]
    evidence_refs: list[str] = Field(default_factory=list)


class RemediationAction(BaseModel):
    id: str
    incident_id: str
    action: str
    target: str
    params: dict[str, Any]
    reason: str
    risk: str
    approval: str
    status: str
    dry_run: str
    result: str | None
    decided_by: str | None
    decided_at: datetime | None
    executed_at: datetime | None
    created_at: datetime
    run: int = 1

    @classmethod
    def of(cls, row: db.RemediationAction) -> RemediationAction:
        return cls(
            id=row.id,
            incident_id=row.incident_id,
            action=row.action,
            target=row.target,
            params=row.params or {},
            reason=row.reason or "",
            risk=row.risk,
            approval=row.approval,
            status=row.status,
            dry_run=row.dry_run or "",
            result=row.result,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
            executed_at=row.executed_at,
            created_at=row.created_at,
            run=row.run or 1,
        )


class PostmortemMatch(BaseModel):
    postmortem_id: str
    title: str
    score: float


class Postmortem(BaseModel):
    id: str
    title: str
    project: str | None
    service: str | None
    incident_id: str | None
    category: str
    symptoms: str
    root_cause: str
    resolution: str
    markdown: str
    tags: list[str]
    created_at: datetime
    source: str

    @classmethod
    def of(cls, row: db.Postmortem) -> Postmortem:
        return cls(
            id=row.id,
            title=row.title,
            project=row.project,
            service=row.service,
            incident_id=row.incident_id,
            category=row.category,
            symptoms=row.symptoms or "",
            root_cause=row.root_cause or "",
            resolution=row.resolution or "",
            markdown=row.markdown or "",
            tags=[str(t) for t in (row.tags or [])],
            created_at=row.created_at,
            source=row.source,
        )


class IncidentDetail(Incident):
    steps: list[AgentStep]
    rca: RCA | None
    actions: list[RemediationAction]
    similar_postmortems: list[PostmortemMatch]
    postmortem_id: str | None


class ServiceStatus(BaseModel):
    project: str
    service: str
    container: str
    state: Literal["running", "exited", "restarting", "paused", "missing", "unknown"]
    health: Literal["healthy", "unhealthy", "starting", "none"]
    cpu_percent: float | None = None
    memory_bytes: int | None = None
    memory_limit_bytes: int | None = None
    restart_count: int = 0
    image: str | None = None
    uptime_seconds: float | None = None
    open_incidents: int = 0


class AuditOut(BaseModel):
    id: str
    at: datetime
    actor: str
    action: str
    target: str
    detail: str
    incident_id: str | None

    @classmethod
    def of(cls, row: db.AuditEntry) -> AuditOut:
        return cls(
            id=row.id,
            at=row.at,
            actor=row.actor,
            action=row.action,
            target=row.target or "",
            detail=row.detail or "",
            incident_id=row.incident_id,
        )


class NoteIn(BaseModel):
    note: str | None = None


class ManualIncidentIn(BaseModel):
    title: str = Field(min_length=1)
    project: str | None = None
    service: str | None = None
    severity: Severity = "warning"
    description: str = ""


class PostmortemIn(BaseModel):
    title: str = Field(min_length=1)
    project: str | None = None
    service: str | None = None
    category: Category = "unknown"
    symptoms: str = ""
    root_cause: str = ""
    resolution: str = ""
    markdown: str | None = None
    tags: list[str] = Field(default_factory=list)


class SearchIn(BaseModel):
    query: str
    limit: int = Field(5, ge=1, le=50)
