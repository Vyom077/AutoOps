from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from autoops.alerts import Alert, GenericAlert, from_alertmanager, from_generic
from autoops.api.deps import get_services
from autoops.services import Services

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


class IngestOut(BaseModel):
    action: str
    incident_id: str | None


class WebhookOut(BaseModel):
    received: int
    results: list[IngestOut]


async def _ingest(services: Services, alerts: list[Alert]) -> WebhookOut:
    assert services.incidents is not None
    results = await services.incidents.ingest_alerts(alerts)
    return WebhookOut(
        received=len(alerts),
        results=[
            IngestOut(action=r.action, incident_id=r.incident.id if r.incident else None)
            for r in results
        ],
    )


@router.post("/alertmanager", response_model=WebhookOut)
async def alertmanager_webhook(
    payload: dict[str, Any], services: Services = Depends(get_services)
) -> WebhookOut:
    return await _ingest(services, from_alertmanager(payload, services.projects.registry))


@router.post("/grafana", response_model=WebhookOut)
async def grafana_webhook(
    payload: dict[str, Any], services: Services = Depends(get_services)
) -> WebhookOut:
    return await _ingest(
        services, from_alertmanager(payload, services.projects.registry, source="grafana")
    )


@router.post("/generic", response_model=WebhookOut)
async def generic_webhook(
    payload: GenericAlert, services: Services = Depends(get_services)
) -> WebhookOut:
    return await _ingest(services, [from_generic(payload, services.projects.registry)])


class GitWebhookOut(BaseModel):
    event: str
    merged: bool
    incidents: list[str] = []


def _verify_git_signature(request: Request, body: bytes, secret: str) -> str:
    """Returns "github" or "gitlab" when the request proves it knows the secret, else raises.

    GitHub signs the body (`X-Hub-Signature-256: sha256=<hmac>`); GitLab sends the secret
    itself in `X-Gitlab-Token`. Both are compared in constant time."""
    gh = request.headers.get("x-hub-signature-256")
    if gh:
        expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(gh, expected):
            return "github"
        raise HTTPException(401, "bad signature")
    gl = request.headers.get("x-gitlab-token")
    if gl is not None:
        if hmac.compare_digest(gl, secret):
            return "gitlab"
        raise HTTPException(401, "bad token")
    raise HTTPException(401, "missing signature")


@router.post("/git", response_model=GitWebhookOut)
async def git_webhook(
    request: Request, services: Services = Depends(get_services)
) -> GitWebhookOut:
    """Instant merge detection. Add this URL as a webhook on the repository (GitHub: event
    "Pull requests"; GitLab: "Merge request events") with the secret from
    AUTOOPS_GIT_WEBHOOK_SECRET. Without it AutoOps still notices a merge by polling."""
    secret = services.env.git_webhook_secret.strip()
    if not secret:
        raise HTTPException(404, "git webhooks are off: set AUTOOPS_GIT_WEBHOOK_SECRET")
    body = await request.body()
    provider = _verify_git_signature(request, body, secret)
    try:
        payload = json.loads(body or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "body is not JSON") from exc
    url = ""
    merged = False
    event = "ignored"
    if provider == "github":
        event = request.headers.get("x-github-event", "")
        pr = payload.get("pull_request") or {}
        merged = (
            event == "pull_request" and payload.get("action") == "closed" and bool(pr.get("merged"))
        )
        url = str(pr.get("html_url") or "")
    else:
        event = request.headers.get("x-gitlab-event", "")
        attrs = payload.get("object_attributes") or {}
        merged = event == "Merge Request Hook" and (
            attrs.get("action") == "merge" or attrs.get("state") == "merged"
        )
        url = str(attrs.get("url") or "")
    ids: list[str] = []
    if merged and url and services.pr_watcher is not None:
        ids = await services.pr_watcher.on_merge_event(url)
    return GitWebhookOut(event=event, merged=merged, incidents=ids)
