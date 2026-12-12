from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autoops.api.deps import get_services, get_session
from autoops.audit import audit
from autoops.db import Postmortem as PostmortemRow
from autoops.schemas import Postmortem, PostmortemIn, PostmortemMatch, SearchIn
from autoops.services import Services

router = APIRouter(prefix="/postmortems", tags=["knowledge"])


@router.get("", response_model=list[Postmortem])
async def list_postmortems(
    q: str | None = None,
    project: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
    services: Services = Depends(get_services),
) -> list[Postmortem]:
    if q:
        matches = await services.knowledge.search(q, limit=limit, project=project)
        out = []
        for m in matches:
            row = await session.get(PostmortemRow, m.postmortem_id)
            if row is not None:
                out.append(Postmortem.of(row))
        return out
    stmt = select(PostmortemRow).order_by(PostmortemRow.created_at.desc()).limit(limit)
    if project:
        stmt = stmt.where(PostmortemRow.project == project)
    return [Postmortem.of(r) for r in (await session.execute(stmt)).scalars()]


@router.post("/search", response_model=list[PostmortemMatch])
async def search_postmortems(
    body: SearchIn, services: Services = Depends(get_services)
) -> list[PostmortemMatch]:
    return await services.knowledge.search(body.query, limit=body.limit)


@router.get("/{postmortem_id}", response_model=Postmortem)
async def get_postmortem(
    postmortem_id: str, session: AsyncSession = Depends(get_session)
) -> Postmortem:
    row = await session.get(PostmortemRow, postmortem_id)
    if row is None:
        raise HTTPException(404, "postmortem not found")
    return Postmortem.of(row)


@router.post("", response_model=Postmortem, status_code=201)
async def create_postmortem(
    body: PostmortemIn, services: Services = Depends(get_services)
) -> Postmortem:
    row = await services.knowledge.create(body, source="manual")
    await audit(services.db, "user", "postmortem_create", row.title)
    return Postmortem.of(row)


@router.delete("/{postmortem_id}", status_code=204)
async def delete_postmortem(
    postmortem_id: str, services: Services = Depends(get_services)
) -> Response:
    if not await services.knowledge.delete(postmortem_id):
        raise HTTPException(404, "postmortem not found")
    await audit(services.db, "user", "postmortem_delete", postmortem_id)
    return Response(status_code=204)
