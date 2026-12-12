"""Login / logout / who-am-I. These endpoints are public (see :mod:`autoops.auth`)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from autoops.audit import audit
from autoops.auth import COOKIE_NAME, AuthManager, client_ip, is_https

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    password: str


def _manager(request: Request) -> AuthManager:
    return request.app.state.auth


async def _audit(request: Request, actor: str, action: str, detail: str = "") -> None:
    try:
        services = request.app.state.services
        await audit(services.db, actor, action, "auth", detail)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001  # auditing must never break (or reveal) a login
        log.warning("audit of %s failed: %s", action, exc)


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response) -> dict[str, object]:
    auth = _manager(request)
    if not auth.enabled:
        expires = datetime.now(UTC) + timedelta(hours=auth.sec.session_hours)
        return {"ok": True, "expires_at": expires.isoformat()}
    ip = client_ip(request)
    wait = auth.retry_after(ip)
    if wait:
        await _audit(request, "system", "login_blocked", f"too many failures from {ip}")
        raise HTTPException(
            status_code=429, detail="too many login attempts", headers={"Retry-After": str(wait)}
        )
    if not auth.check_password(body.password):
        auth.record_failure(ip)
        await _audit(request, "system", "login_failed", f"from {ip}")
        raise HTTPException(status_code=401, detail="invalid password")
    auth.clear_failures(ip)
    session = auth.issue()
    response.set_cookie(
        COOKIE_NAME,
        session.token,
        max_age=int(auth.sec.session_hours * 3600),
        httponly=True,
        samesite="lax",
        secure=is_https(request),
        path="/",
    )
    await _audit(request, "user", "login", f"from {ip}")
    return {"ok": True, "expires_at": session.expires_at.isoformat()}


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict[str, bool]:
    auth = _manager(request)
    token = request.cookies.get(COOKIE_NAME)
    if auth.enabled and auth.verify_session(token):
        await _audit(request, "user", "logout", f"from {client_ip(request)}")
    auth.revoke(token)
    response.delete_cookie(
        COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=is_https(request)
    )
    return {"ok": True}


@router.get("/me")
async def me(request: Request) -> dict[str, bool]:
    auth = _manager(request)
    return {
        "authenticated": bool(getattr(request.state, "authenticated", False)),
        "auth_enabled": auth.enabled,
    }
