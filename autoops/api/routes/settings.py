from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from autoops.api.deps import get_services
from autoops.audit import audit
from autoops.llm import providers as prov
from autoops.services import Services
from autoops.settings_store import SettingsIn, SettingsOut

router = APIRouter(prefix="/settings", tags=["settings"])
SECRET_FIELDS = {
    "openai_api_key",
    "anthropic_api_key",
    "gemini_api_key",
    "slack_webhook",
    "github_token",
    "gitlab_token",
}


@router.get("", response_model=SettingsOut)
async def get_settings(services: Services = Depends(get_services)) -> SettingsOut:
    return SettingsOut.of(services.settings, services.settings_store.overridden)


@router.put("", response_model=SettingsOut)
@router.patch("", response_model=SettingsOut)
async def put_settings(body: SettingsIn, services: Services = Depends(get_services)) -> SettingsOut:
    """Partial update (deep merge): omitted fields and omitted secrets keep their value."""
    current, changed = await services.settings_store.update(body)
    if changed:
        shown = sorted(
            f"{k}=<secret>" if k in SECRET_FIELDS else f"{k}={getattr(current, k)}" for k in changed
        )
        await audit(services.db, "user", "settings_update", "settings", ", ".join(shown))
    return SettingsOut.of(current, services.settings_store.overridden)


class TestLLMIn(BaseModel):
    """Which provider to test (default: the one behind the fast role) and, optionally, which
    role's model to use for the test."""

    provider: prov.ProviderId | None = None
    role: prov.Role | None = None


@router.post("/test-llm")
async def test_llm(
    body: TestLLMIn | None = None, services: Services = Depends(get_services)
) -> dict[str, Any]:
    """Plain-language connection test. With a `provider`, that provider is tested on its own
    (and its model list is returned when it can say which models the key may use)."""
    if body is None or body.provider is None:
        return await services.llm.test()
    result = await services.llm.test(provider=body.provider, role=body.role)
    if result.get("ok"):
        result["models"] = await services.llm.list_models(body.provider)
    return result


@router.get("/models")
async def list_models(
    provider: prov.ProviderId = "openai", services: Services = Depends(get_services)
) -> list[dict[str, str]]:
    return [{"id": m} for m in await services.llm.list_models(provider)]


@router.get("/llm-presets")
async def llm_presets() -> dict[str, Any]:
    """Default and suggested models per provider and role (the dashboard's pickers)."""
    return {
        "providers": {
            pid: {
                "label": info.label,
                "host": info.host,
                "key_url": info.key_url,
                "embeddings": info.embeddings,
                "defaults": prov.PRESETS[pid],
                "models": prov.SUGGESTED_MODELS[pid],
                "embed_models": prov.SUGGESTED_EMBED[pid],
            }
            for pid, info in prov.PROVIDERS.items()
        },
        "roles": prov.ROLE_HELP,
    }
