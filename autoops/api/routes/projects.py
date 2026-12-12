from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from autoops.api.deps import get_services
from autoops.audit import audit
from autoops.network import (
    NetworkError,
    join_project_networks,
    leave_project_networks,
    network_info,
)
from autoops.profiles import Approval, ProjectProfile, RemediationRule, Service, Telemetry
from autoops.projects_store import ProjectExists, ProjectNotFound
from autoops.readiness import check_readiness, create_test_incident
from autoops.schemas import Incident as IncidentOut
from autoops.schemas import ServiceStatus
from autoops.schemas_ops import NetworkInfo, Readiness
from autoops.services import Services
from autoops.tools.docker import ContainerInfo
from autoops.watchers.service_monitor import collect_service_statuses

router = APIRouter(tags=["projects"])


class DiscoverIn(BaseModel):
    compose_project: str


class LogsOut(BaseModel):
    lines: list[str]


def _profile_or_404(services: Services, project: str) -> ProjectProfile:
    profile = services.projects.get(project)
    if profile is None:
        raise HTTPException(404, f"unknown project '{project}'")
    return profile


@router.get("/projects", response_model=list[ProjectProfile])
async def list_projects(services: Services = Depends(get_services)) -> list[ProjectProfile]:
    return services.projects.list()


@router.post("/projects", response_model=ProjectProfile, status_code=201)
async def create_project(
    profile: ProjectProfile, services: Services = Depends(get_services)
) -> ProjectProfile:
    try:
        created = await services.projects.create(profile)
    except ProjectExists as exc:
        raise HTTPException(409, f"project '{exc}' already exists") from exc
    await audit(services.db, "user", "project_create", created.project)
    await services.join_project_networks(created)
    return created


@router.post("/projects/discover", response_model=ProjectProfile)
async def discover_project(
    body: DiscoverIn, services: Services = Depends(get_services)
) -> ProjectProfile:
    if services.docker is None:
        raise HTTPException(503, "Docker is not available")
    containers = await services.docker.list_containers(body.compose_project)
    if not containers:
        raise HTTPException(404, f"no containers for compose project '{body.compose_project}'")
    return draft_profile(body.compose_project, containers, services.env.prometheus_url or None)


@router.get("/projects/{project}", response_model=ProjectProfile)
async def get_project(project: str, services: Services = Depends(get_services)) -> ProjectProfile:
    return _profile_or_404(services, project)


@router.put("/projects/{project}", response_model=ProjectProfile)
async def replace_project(
    project: str, profile: ProjectProfile, services: Services = Depends(get_services)
) -> ProjectProfile:
    try:
        updated = await services.projects.replace(project, profile)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"unknown project '{project}'") from exc
    except ProjectExists as exc:
        raise HTTPException(409, f"project '{exc}' already exists") from exc
    await audit(
        services.db,
        "user",
        "project_update",
        updated.project,
        f"enabled={updated.enabled} mode_override={updated.mode_override}",
    )
    if updated.enabled:
        await services.join_project_networks(updated)
    return updated


@router.delete("/projects/{project}", status_code=204)
async def delete_project(project: str, services: Services = Depends(get_services)) -> Response:
    try:
        await services.projects.delete(project)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"unknown project '{project}'") from exc
    await audit(services.db, "user", "project_delete", project)
    return Response(status_code=204)


@router.get("/projects/{project}/services", response_model=list[ServiceStatus])
async def project_services(
    project: str, services: Services = Depends(get_services)
) -> list[ServiceStatus]:
    profile = _profile_or_404(services, project)
    counts = await services.open_incident_counts(project)
    return await collect_service_statuses(services.docker, profile, counts)


@router.get("/projects/{project}/services/{service}/logs", response_model=LogsOut)
async def service_logs(
    project: str,
    service: str,
    tail: int = Query(200, ge=1, le=5000),
    services: Services = Depends(get_services),
) -> LogsOut:
    profile = _profile_or_404(services, project)
    svc = profile.services.get(service)
    if svc is None:
        raise HTTPException(404, f"unknown service '{service}'")
    if services.docker is None:
        raise HTTPException(503, "Docker is not available")
    try:
        lines = await services.docker.logs(svc.container, tail=tail)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(404, f"cannot read logs of {svc.container}: {exc}") from exc
    return LogsOut(lines=lines)


@router.get("/projects/{project}/network", response_model=NetworkInfo)
async def get_network(project: str, services: Services = Depends(get_services)) -> NetworkInfo:
    profile = _profile_or_404(services, project)
    return await network_info(services.docker, profile)


async def _network_action(services: Services, project: str, action: str, verb: str) -> NetworkInfo:
    profile = _profile_or_404(services, project)
    try:
        changed = await (join_project_networks if action == "join" else leave_project_networks)(
            services.docker, profile
        )
    except NetworkError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"cannot {action} the project's networks: {exc}") from exc
    if changed:
        await audit(
            services.db, "user", f"network_{action}", project, f"{verb} {', '.join(changed)}"
        )
    return await network_info(services.docker, profile)


@router.post("/projects/{project}/network/join", response_model=NetworkInfo)
async def join_network(project: str, services: Services = Depends(get_services)) -> NetworkInfo:
    return await _network_action(services, project, "join", "joined")


@router.post("/projects/{project}/network/leave", response_model=NetworkInfo)
async def leave_network(project: str, services: Services = Depends(get_services)) -> NetworkInfo:
    return await _network_action(services, project, "leave", "left")


@router.get("/projects/{project}/readiness", response_model=Readiness)
async def get_readiness(project: str, services: Services = Depends(get_services)) -> Readiness:
    return await check_readiness(services, _profile_or_404(services, project))


@router.post("/projects/{project}/readiness/test-incident", response_model=IncidentOut)
async def post_test_incident(
    project: str, services: Services = Depends(get_services)
) -> IncidentOut:
    profile = _profile_or_404(services, project)
    if not profile.enabled:
        raise HTTPException(409, f"project '{project}' is disabled; enable it first")
    return IncidentOut.of(await create_test_incident(services, profile))


@router.get("/docker/compose-projects")
async def compose_projects(services: Services = Depends(get_services)) -> list[dict[str, Any]]:
    if services.docker is None:
        return []
    counts = Counter(
        c.compose_project for c in await services.docker.list_containers() if c.compose_project
    )
    return [{"name": name, "containers": n} for name, n in sorted(counts.items())]


# ---- discovery ----

_TYPE_HINTS = (
    ("postgres", "postgres"),
    ("redis", "redis"),
    ("qdrant", "qdrant"),
    ("mysql", "mysql"),
    ("mariadb", "mysql"),
    ("mongo", "mongo"),
    ("nginx", "frontend"),
    ("caddy", "frontend"),
    ("traefik", "frontend"),
    ("exporter", "exporter"),
)


def guess_type(info: ContainerInfo) -> str:
    image = (info.image or "").lower()
    name = (info.compose_service or info.name).lower()
    for needle, kind in _TYPE_HINTS:
        if needle in name and kind == "exporter":
            return "exporter"
    for needle, kind in _TYPE_HINTS:
        if needle in image or needle in name:
            return kind
    if any(word in name for word in ("web", "frontend", "ui")):
        return "frontend"
    return "app"


def draft_profile(
    compose_project: str, containers: list[ContainerInfo], prometheus: str | None
) -> ProjectProfile:
    services: dict[str, Service] = {}
    for info in sorted(containers, key=lambda c: c.compose_service or c.name):
        name = info.compose_service or info.name
        if name in services:
            continue
        kind = guess_type(info)
        services[name] = Service(
            container=info.name,
            type=kind,
            health=None,
            critical=kind in ("app", "postgres", "mysql", "mongo"),
        )
    by_type: dict[str, list[str]] = {}
    for name, svc in services.items():
        by_type.setdefault(svc.type, []).append(name)
    stateless = [
        n for n, s in services.items() if s.type in ("app", "frontend", "qdrant", "exporter")
    ]
    stateful = [n for n, s in services.items() if n not in stateless]
    rules: list[RemediationRule] = []
    if stateless:
        rules.append(
            RemediationRule(action="restart_container", targets=stateless, approval=Approval.AUTO)
        )
        rules.append(
            RemediationRule(action="start_container", targets=stateless, approval=Approval.AUTO)
        )
    if stateful:
        rules.append(
            RemediationRule(action="restart_container", targets=stateful, approval=Approval.HUMAN)
        )
        rules.append(
            RemediationRule(action="start_container", targets=stateful, approval=Approval.HUMAN)
        )
    if by_type.get("redis"):
        rules.append(
            RemediationRule(
                action="flush_redis_keys", targets=by_type["redis"], approval=Approval.HUMAN
            )
        )
    if by_type.get("postgres"):
        rules.append(
            RemediationRule(
                action="kill_idle_pg_connections",
                targets=by_type["postgres"],
                approval=Approval.AUTO,
            )
        )
    if by_type.get("mysql"):
        rules.append(
            RemediationRule(
                action="kill_idle_mysql_connections",
                targets=by_type["mysql"],
                approval=Approval.AUTO,
            )
        )
    if by_type.get("mongo"):
        rules.append(
            RemediationRule(
                action="kill_slow_mongo_operations",
                targets=by_type["mongo"],
                approval=Approval.HUMAN,
            )
        )
    return ProjectProfile(
        project=compose_project,
        compose_project=compose_project,
        description=f"Discovered from running compose project '{compose_project}'.",
        services=services,
        telemetry=Telemetry(prometheus=prometheus, logs="docker"),
        remediation=rules,
        repository=None,
        enabled=True,
        mode_override=None,
    )
