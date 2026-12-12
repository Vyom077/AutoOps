"""Deploy a merged fix from the dashboard (see autoops/deploy.py)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from autoops.api.deps import get_services
from autoops.deploy import DeploymentOut, DeployPlan, DeployRefused
from autoops.services import Services

router = APIRouter(tags=["deployments"])


def _runner(services: Services):  # noqa: ANN202
    assert services.deployments is not None
    return services.deployments


def _refuse(exc: DeployRefused) -> HTTPException:
    return HTTPException(exc.status, {"message": exc.message, "code": exc.code})


@router.get("/incidents/{incident_id}/deploy-plan", response_model=DeployPlan)
async def deploy_plan(incident_id: str, services: Services = Depends(get_services)) -> DeployPlan:
    """What "Deploy this fix" would do, and whether it can (feeds the button and the dialog)."""
    try:
        return await _runner(services).plan(incident_id)
    except LookupError:
        raise HTTPException(404, "incident not found") from None


@router.post("/incidents/{incident_id}/deploy", response_model=DeploymentOut, status_code=201)
async def deploy(incident_id: str, services: Services = Depends(get_services)) -> DeploymentOut:
    """Start the deployment of the merged fix. The click is the approval; it streams over SSE
    (`deployment.updated`, `deployment.log`) and is stored (GET /deployments/{id})."""
    try:
        return await _runner(services).start(incident_id)
    except DeployRefused as exc:
        raise _refuse(exc) from None


@router.get("/deployments", response_model=list[DeploymentOut])
async def list_deployments(
    incident_id: str | None = None,
    project: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    services: Services = Depends(get_services),
) -> list[DeploymentOut]:
    return await _runner(services).list(incident_id, project, limit)


@router.get("/deployments/{deployment_id}", response_model=DeploymentOut)
async def get_deployment(
    deployment_id: str, services: Services = Depends(get_services)
) -> DeploymentOut:
    out = await _runner(services).get(deployment_id)
    if out is None:
        raise HTTPException(404, "deployment not found")
    return out


@router.post("/deployments/{deployment_id}/rollback", response_model=DeploymentOut, status_code=201)
async def rollback(deployment_id: str, services: Services = Depends(get_services)) -> DeploymentOut:
    try:
        return await _runner(services).rollback(deployment_id)
    except DeployRefused as exc:
        raise _refuse(exc) from None


@router.post("/deployments/{deployment_id}/cancel", response_model=DeploymentOut)
async def cancel(deployment_id: str, services: Services = Depends(get_services)) -> DeploymentOut:
    try:
        return await _runner(services).cancel(deployment_id)
    except DeployRefused as exc:
        raise _refuse(exc) from None
