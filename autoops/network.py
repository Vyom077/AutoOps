"""AutoOps joins the Docker networks of the projects it watches (target containers are not touched).

Joining makes the projects' `health` URLs (``http://api:8000/health``) resolvable from AutoOps.
Everything here is idempotent; failures are reported, never raised into the caller's flow.
"""

from __future__ import annotations

import logging

from autoops.profiles import ProjectProfile
from autoops.schemas_ops import NetworkEntry, NetworkInfo
from autoops.tools.docker import DEFAULT_NETWORKS, SHARED_NETWORK, DockerAPI

log = logging.getLogger(__name__)


class NetworkError(RuntimeError):
    """The request cannot be carried out (not containerized, Docker unavailable...)."""


async def project_networks(docker: DockerAPI, profile: ProjectProfile) -> dict[str, list[str]]:
    """Network name -> project containers attached to it (default networks excluded)."""
    out: dict[str, list[str]] = {}
    for service in profile.services.values():
        for network in await docker.container_networks(service.container):
            if network not in DEFAULT_NETWORKS:
                out.setdefault(network, []).append(service.container)
    return out


async def network_info(docker: DockerAPI | None, profile: ProjectProfile) -> NetworkInfo:
    if docker is None:
        return NetworkInfo(self_container=None, networks=[])
    me = await docker.self_container_id()
    mine = set(await docker.container_networks(me)) if me else set()
    networks = await project_networks(docker, profile)
    return NetworkInfo(
        self_container=me,
        networks=[
            NetworkEntry(name=name, joined=name in mine, containers=sorted(containers))
            for name, containers in sorted(networks.items())
        ],
    )


async def _require_self(docker: DockerAPI | None) -> tuple[DockerAPI, str]:
    if docker is None:
        raise NetworkError("Docker is not available")
    me = await docker.self_container_id()
    if not me:
        raise NetworkError(
            "AutoOps is not running in a container (or cannot find itself), so there is "
            "nothing to join. Set AUTOOPS_SELF_CONTAINER to its container name."
        )
    return docker, me


async def join_project_networks(docker: DockerAPI | None, profile: ProjectProfile) -> list[str]:
    """Connect AutoOps to every network of the project it is not on yet. Returns joined names."""
    docker, me = await _require_self(docker)
    mine = set(await docker.container_networks(me))
    joined: list[str] = []
    for network in await project_networks(docker, profile):
        if network in mine:
            continue
        await docker.connect_network(me, network)
        joined.append(network)
        log.info("joined docker network %s (project %s)", network, profile.project)
    return joined


async def leave_project_networks(docker: DockerAPI | None, profile: ProjectProfile) -> list[str]:
    """Disconnect AutoOps from the project's networks (never the shared `autoops-net`)."""
    docker, me = await _require_self(docker)
    mine = set(await docker.container_networks(me))
    left: list[str] = []
    for network in await project_networks(docker, profile):
        if network == SHARED_NETWORK or network not in mine:
            continue
        await docker.disconnect_network(me, network)
        left.append(network)
        log.info("left docker network %s (project %s)", network, profile.project)
    return left


async def auto_join(docker: DockerAPI | None, profile: ProjectProfile) -> list[str]:
    """Best-effort join used on project create / update / enable and at startup."""
    if docker is None or not profile.enabled:
        return []
    try:
        return await join_project_networks(docker, profile)
    except NetworkError as exc:
        log.debug("auto-join skipped for %s: %s", profile.project, exc)
    except Exception as exc:  # noqa: BLE001
        log.warning("auto-join of project %s networks failed: %s", profile.project, exc)
    return []
