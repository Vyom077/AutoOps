"""The remediation action catalog. Project profiles may only allowlist names from here."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Risk = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class ActionSpec:
    action: str
    description: str
    risk: Risk
    params_schema: dict[str, Any] = field(default_factory=dict)
    defaults: dict[str, Any] = field(default_factory=dict)

    def to_api(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "description": self.description,
            "params_schema": self.params_schema,
            "risk": self.risk,
        }


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


CATALOG: dict[str, ActionSpec] = {
    spec.action: spec
    for spec in [
        ActionSpec(
            "restart_container",
            "Restart the service's container (docker restart).",
            "low",
            _schema({}),
        ),
        ActionSpec(
            "start_container",
            "Start a stopped or exited container (docker start).",
            "low",
            _schema({}),
        ),
        ActionSpec(
            "stop_container",
            "Stop the container (docker stop). Takes the service offline.",
            "high",
            _schema({}),
        ),
        ActionSpec(
            "flush_redis_keys",
            "Delete Redis keys matching a pattern (`*` flushes everything).",
            "medium",
            _schema({"pattern": {"type": "string", "default": "*"}}),
            {"pattern": "*"},
        ),
        ActionSpec(
            "kill_idle_pg_connections",
            "Terminate Postgres connections idle for longer than N seconds.",
            "low",
            _schema({"idle_seconds": {"type": "number", "default": 60, "minimum": 0}}),
            {"idle_seconds": 60},
        ),
        ActionSpec(
            "kill_idle_mysql_connections",
            "Terminate MySQL / MariaDB connections idle for longer than N seconds.",
            "low",
            _schema({"idle_seconds": {"type": "number", "default": 60, "minimum": 0}}),
            {"idle_seconds": 60},
        ),
        ActionSpec(
            "kill_slow_mongo_operations",
            "Kill MongoDB operations running longer than N seconds (user databases only).",
            "medium",
            _schema({"seconds": {"type": "number", "default": 30, "minimum": 1}}),
            {"seconds": 30},
        ),
        ActionSpec(
            "scale_service",
            "Run N replicas of the service (clones of its container).",
            "medium",
            _schema({"replicas": {"type": "integer", "minimum": 0}}, ["replicas"]),
        ),
        ActionSpec(
            "rollback_image",
            "Recreate the container from a previous image tag.",
            "high",
            _schema({"image": {"type": "string"}}, ["image"]),
        ),
        ActionSpec(
            "open_pull_request",
            "Open a pull request (GitHub) or merge request (GitLab) with a code/config fix.",
            "medium",
            _schema(
                {
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "branch": {"type": "string"},
                    "files": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "content": {"type": "string"},
                            },
                            "required": ["path", "content"],
                        },
                    },
                },
                ["title", "body", "branch", "files"],
            ),
        ),
        ActionSpec(
            "noop_escalate",
            "Do nothing automatically; hand the incident to a human.",
            "low",
            _schema({"message": {"type": "string"}}),
        ),
    ]
}

RISK_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}


def get_spec(action: str) -> ActionSpec:
    try:
        return CATALOG[action]
    except KeyError as exc:
        raise ValueError(f"unknown remediation action '{action}'") from exc


def with_defaults(action: str, params: dict[str, Any] | None) -> dict[str, Any]:
    return {**get_spec(action).defaults, **(params or {})}
