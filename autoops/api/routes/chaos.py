from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from autoops.api.deps import get_services
from autoops.services import Services

router = APIRouter(prefix="/chaos", tags=["chaos"])


@router.get("/scenarios")
async def list_scenarios(services: Services = Depends(get_services)) -> list[dict[str, Any]]:
    return [s.summary() for s in services.chaos.scenarios()]


@router.get("/runs")
async def list_runs(
    limit: int = Query(50, ge=1, le=500), services: Services = Depends(get_services)
) -> list[dict[str, Any]]:
    return [
        {
            "run_id": r.id,
            "scenario": r.scenario,
            "project": r.project,
            "kind": r.kind,
            "started_at": r.started_at,
            "finished_at": r.finished_at,
            "status": r.status,
            "incident_ids": list(r.incident_ids or []),
            "log": list(r.log or []),
            "error": r.error,
        }
        for r in await services.chaos.runs(limit)
    ]


@router.post("/scenarios/{name}/run")
async def run_scenario(name: str, services: Services = Depends(get_services)) -> dict[str, Any]:
    try:
        run = await services.chaos.run(name)
    except KeyError as exc:
        raise HTTPException(404, f"unknown scenario '{name}'") from exc
    return {"run_id": run.id, "started_at": run.started_at}


@router.post("/scenarios/{name}/recover")
async def recover_scenario(
    name: str, services: Services = Depends(get_services)
) -> dict[str, bool]:
    try:
        ok = await services.chaos.recover(name)
    except KeyError as exc:
        raise HTTPException(404, f"unknown scenario '{name}'") from exc
    return {"ok": ok}
