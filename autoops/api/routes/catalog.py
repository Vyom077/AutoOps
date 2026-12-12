from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from autoops.remediation.catalog import CATALOG

router = APIRouter(tags=["meta"])


@router.get("/catalog/actions")
async def catalog_actions() -> list[dict[str, Any]]:
    return [spec.to_api() for spec in CATALOG.values()]
