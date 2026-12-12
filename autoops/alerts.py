"""Normalize incoming alert webhooks (Alertmanager, Grafana, generic) into one Alert model."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from autoops.profiles import ProfileRegistry


class Severity(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class AlertStatus(StrEnum):
    FIRING = "firing"
    RESOLVED = "resolved"


_SEVERITY_ALIASES = {
    "critical": Severity.CRITICAL,
    "crit": Severity.CRITICAL,
    "page": Severity.CRITICAL,
    "high": Severity.CRITICAL,
    "error": Severity.CRITICAL,
    "warning": Severity.WARNING,
    "warn": Severity.WARNING,
    "medium": Severity.WARNING,
    "info": Severity.INFO,
    "low": Severity.INFO,
    "none": Severity.INFO,
}


def parse_severity(value: str | None) -> Severity:
    return _SEVERITY_ALIASES.get((value or "").strip().lower(), Severity.WARNING)


class Alert(BaseModel):
    source: str
    name: str
    status: AlertStatus = AlertStatus.FIRING
    severity: Severity = Severity.WARNING
    project: str | None = None
    service: str | None = None
    summary: str = ""
    description: str = ""
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    raw: dict[str, Any] = Field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        """Stable identity used to group repeated alerts into one incident."""
        key = f"{self.project}|{self.service}|{self.name}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    @property
    def title(self) -> str:
        target = "/".join(p for p in (self.project, self.service) if p)
        text = self.summary or self.name
        return f"[{target}] {text}" if target else text


def _parse_time(value: str | None) -> datetime:
    if not value or value.startswith("0001-01-01"):
        return datetime.now(UTC)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


def from_alertmanager(
    payload: dict[str, Any], registry: ProfileRegistry, source: str = "alertmanager"
) -> list[Alert]:
    """Alertmanager webhook format (Grafana unified alerting uses the same shape)."""
    common_labels = payload.get("commonLabels") or {}
    alerts: list[Alert] = []
    for item in payload.get("alerts") or []:
        labels = {**common_labels, **(item.get("labels") or {})}
        labels = {str(k): str(v) for k, v in labels.items()}
        annotations = {str(k): str(v) for k, v in (item.get("annotations") or {}).items()}
        project, service = registry.resolve(labels)
        alerts.append(
            Alert(
                source=source,
                name=labels.get("alertname", "UnknownAlert"),
                status=AlertStatus(item.get("status") or payload.get("status") or "firing"),
                severity=parse_severity(labels.get("severity")),
                project=project,
                service=service,
                summary=annotations.get("summary", ""),
                description=annotations.get("description", ""),
                labels=labels,
                annotations=annotations,
                starts_at=_parse_time(item.get("startsAt")),
                raw=item,
            )
        )
    return alerts


class GenericAlert(BaseModel):
    """Minimal format for any tool that can POST JSON (cron jobs, custom health checks, CI)."""

    name: str
    status: AlertStatus = AlertStatus.FIRING
    severity: str = "warning"
    project: str | None = None
    service: str | None = None
    container: str | None = None
    summary: str = ""
    description: str = ""
    labels: dict[str, str] = Field(default_factory=dict)


def from_generic(payload: GenericAlert, registry: ProfileRegistry) -> Alert:
    labels = dict(payload.labels)
    for key in ("project", "service"):
        if getattr(payload, key):
            labels[key] = getattr(payload, key)
    if payload.container:
        labels["container"] = payload.container
    project, service = registry.resolve(labels)
    return Alert(
        source="generic",
        name=payload.name,
        status=payload.status,
        severity=parse_severity(payload.severity),
        project=project,
        service=service,
        summary=payload.summary,
        description=payload.description,
        labels=labels,
        raw=payload.model_dump(mode="json"),
    )
