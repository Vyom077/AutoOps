"""Project profiles: one per monitored project (YAML seeds, stored in the database).

A profile tells AutoOps which containers belong to a project, where its telemetry lives,
and which remediation actions it is allowed to take (and whether they need a human).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from autoops.config import Mode
from autoops.remediation.catalog import CATALOG


class Approval(StrEnum):
    AUTO = "auto"  # may run without a human in autonomous mode
    HUMAN = "human"  # always requires a human click, even in autonomous mode


class Deploy(BaseModel):
    """How a merged fix reaches this service when the user clicks "Deploy" in the dashboard.

    * ``build``: fetch the merged commit from the Git host, build an image from ``context`` +
      ``dockerfile`` and replace the container with it (nothing needs to be mounted).
    * ``pull``: pull ``image`` (a tag your CI publishes) and replace the container.
    * ``webhook``: POST to ``webhook_url`` (CI/CD, Portainer, Coolify ...) and wait for the
      container to be replaced.
    * ``none``: AutoOps does not deploy; deploy yourself and press "I deployed it".
    """

    method: Literal["none", "build", "pull", "webhook"] = "none"
    context: str = "."  # sub-directory of the repository used as the build context
    dockerfile: str = "Dockerfile"  # relative to `context`
    image: str | None = None  # tag to build / pull; default: the container's current image
    webhook_url: str | None = None
    # Write-only: accepted on create/update, never serialized (sent as a Bearer token).
    webhook_token: str | None = Field(default=None, exclude=True)
    health_timeout_seconds: int = Field(90, ge=1, le=3600)
    auto_rollback: bool = True

    @computed_field  # type: ignore[prop-decorator]
    @property
    def webhook_token_set(self) -> bool:
        return bool(self.webhook_token)

    @field_validator("context", "dockerfile")
    @classmethod
    def _relative(cls, value: str) -> str:
        v = value.strip().strip("/") or "."
        if v.startswith("..") or "/../" in f"/{v}/" or value.strip().startswith("/"):
            raise ValueError("must be a path inside the repository (no leading / or ..)")
        return v


class Service(BaseModel):
    container: str
    type: str = "app"  # app | postgres | redis | qdrant | frontend | ...
    health: str | None = None
    critical: bool = False
    deploy: Deploy | None = None


class Telemetry(BaseModel):
    prometheus: str | None = None
    logs: Literal["docker", "loki"] = "docker"


class RemediationRule(BaseModel):
    action: str
    targets: list[str]
    approval: Approval = Approval.HUMAN

    @field_validator("action")
    @classmethod
    def _known_action(cls, value: str) -> str:
        if value not in CATALOG:
            raise ValueError(f"unknown remediation action '{value}'")
        return value


class Repository(BaseModel):
    url: str
    default_branch: str = "main"
    # "auto": github.com -> GitHub, hosts containing "gitlab" -> GitLab. A self-hosted host
    # with another name must say which one it is.
    provider: Literal["auto", "github", "gitlab"] = "auto"
    # Write-only: accepted on create/update, never serialized.
    token: str | None = Field(default=None, exclude=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def token_set(self) -> bool:
        return bool(self.token)


class ProjectProfile(BaseModel):
    project: str = Field(min_length=1, max_length=128)
    compose_project: str | None = None
    description: str = ""
    services: dict[str, Service]
    telemetry: Telemetry = Field(default_factory=Telemetry)
    remediation: list[RemediationRule] = Field(default_factory=list)
    repository: Repository | None = None
    enabled: bool = True
    mode_override: Mode | None = None

    @model_validator(mode="after")
    def _targets_exist(self) -> ProjectProfile:
        for rule in self.remediation:
            unknown = set(rule.targets) - set(self.services)
            if unknown:
                raise ValueError(
                    f"remediation '{rule.action}' targets unknown services: {sorted(unknown)}"
                )
        return self

    def service_for_container(self, container: str) -> str | None:
        container = container.lstrip("/")
        for name, svc in self.services.items():
            if svc.container == container:
                return name
        return None

    def allowed_actions(self, service: str) -> list[RemediationRule]:
        return [r for r in self.remediation if service in r.targets]

    def rule_for(self, action: str, service: str) -> RemediationRule | None:
        """The allowlist rule permitting `action` on `service` (strictest approval wins)."""
        rules = [r for r in self.allowed_actions(service) if r.action == action]
        if not rules:
            return None
        human = [r for r in rules if r.approval == Approval.HUMAN]
        return human[0] if human else rules[0]

    def services_of_type(self, *types: str) -> list[str]:
        return [name for name, svc in self.services.items() if svc.type in types]


def load_profile_file(file: Path) -> ProjectProfile:
    data = yaml.safe_load(file.read_text()) or {}
    try:
        return ProjectProfile.model_validate(data)
    except ValueError as exc:
        raise ValueError(f"invalid profile {file}: {exc}") from exc


class ProfileRegistry:
    """In-memory view of the project profiles, used for fast alert -> project resolution."""

    def __init__(self, profiles: dict[str, ProjectProfile] | None = None):
        self.profiles: dict[str, ProjectProfile] = profiles or {}

    @classmethod
    def load_dir(cls, path: Path) -> ProfileRegistry:
        profiles: dict[str, ProjectProfile] = {}
        if path.is_dir():
            for file in sorted([*path.glob("*.yaml"), *path.glob("*.yml")]):
                profile = load_profile_file(file)
                if profile.project in profiles:
                    raise ValueError(f"duplicate project '{profile.project}' in {file}")
                profiles[profile.project] = profile
        return cls(profiles)

    def get(self, project: str | None) -> ProjectProfile | None:
        return self.profiles.get(project) if project else None

    def enabled(self) -> list[ProjectProfile]:
        return [p for p in self.profiles.values() if p.enabled]

    def find_container(self, container: str) -> tuple[ProjectProfile, str] | None:
        for profile in self.profiles.values():
            svc = profile.service_for_container(container)
            if svc:
                return profile, svc
        return None

    def resolve(self, labels: dict[str, str]) -> tuple[str | None, str | None]:
        """Map alert labels to (project, service).

        Order: explicit `project`/`service` labels, then container name (cAdvisor `name`,
        or `container`), then docker compose labels.
        """
        project = labels.get("project")
        service = labels.get("service")
        if project and service:
            return project, service

        container = labels.get("name") or labels.get("container")
        if container:
            candidates = (
                [self.profiles[project]] if project in self.profiles else self.profiles.values()
            )
            for profile in candidates:
                svc = profile.service_for_container(container)
                if svc:
                    return profile.project, svc

        compose_project = labels.get("container_label_com_docker_compose_project")
        compose_service = labels.get("container_label_com_docker_compose_service")
        if compose_project:
            for profile in self.profiles.values():
                if profile.compose_project == compose_project:
                    if compose_service in profile.services:
                        return profile.project, compose_service
                    return profile.project, service

        return project, service
