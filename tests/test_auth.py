"""Authentication: first-run credentials, login, cookie, throttle, public vs protected, tokens."""

from __future__ import annotations

import logging
import stat
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from qdrant_client import AsyncQdrantClient
from starlette.testclient import TestClient

from autoops.api.main import create_app
from autoops.config import Settings
from autoops.profiles import ProfileRegistry
from autoops.security_config import SecuritySettings
from autoops.services import Overrides
from tests.fakes import FakeDocker, FakeHTTP, FakePrometheus
from tests.test_alerts_api import am_payload

PASSWORD = "correct horse battery staple"


def _app(
    settings_factory: Callable[..., Settings],
    registry: ProfileRegistry,
    data_dir: Path,
    sec: dict[str, Any],
    **settings_kwargs: Any,
):
    security = SecuritySettings(_env_file=None, data_dir=data_dir, auth_enabled=True, **sec)
    overrides = Overrides(
        docker=FakeDocker.for_profile(registry.get("demo-target")),  # type: ignore[arg-type]
        prometheus=FakePrometheus().tool(),
        qdrant=AsyncQdrantClient(":memory:"),
        http=FakeHTTP().client(),
    )
    return create_app(settings_factory(**settings_kwargs), overrides, security)


@pytest.fixture
def secured(settings_factory, registry, tmp_path):
    @asynccontextmanager
    async def build(**sec: Any) -> AsyncIterator[httpx.AsyncClient]:
        sec.setdefault("admin_password", PASSWORD)
        sec.setdefault("secret_key", "k" * 40)
        app = _app(settings_factory, registry, tmp_path / "data", sec)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test/api") as client:
                client.app = app  # type: ignore[attr-defined]
                yield client

    return build


async def login(client: httpx.AsyncClient, password: str = PASSWORD, **kw: Any) -> httpx.Response:
    return await client.post("/auth/login", json={"password": password}, **kw)


async def test_first_run_generates_password_and_key(
    settings_factory, registry, tmp_path, caplog
) -> None:
    caplog.set_level(logging.INFO)
    data = tmp_path / "data"
    app = _app(settings_factory, registry, data, {})
    pw_file, key_file = data / "admin-password", data / "secret.key"
    assert stat.S_IMODE(pw_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    password = pw_file.read_text().strip()
    assert len(password) >= 20 and key_file.read_text().strip() != password
    banner = [r.getMessage() for r in caplog.records if password in r.getMessage()]
    assert len(banner) == 1 and "admin password" in banner[0]
    assert key_file.read_text().strip() not in caplog.text  # the signing key is never logged
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api"
        ) as client:
            assert (await login(client, "wrong")).status_code == 401
            assert (await login(client, password)).status_code == 200
    # a restart reuses the files and does not print the password again
    caplog.clear()
    _app(settings_factory, registry, data, {})
    assert password not in caplog.text
    assert pw_file.read_text().strip() == password


async def test_configured_password_is_not_written_or_logged(
    settings_factory, registry, tmp_path, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    _app(settings_factory, registry, tmp_path / "data", {"admin_password": PASSWORD})
    assert not (tmp_path / "data" / "admin-password").exists()
    assert PASSWORD not in caplog.text


async def test_login_wrong_ok_and_cookie_flags(secured) -> None:
    async with secured() as client:
        r = await login(client, "nope")
        assert r.status_code == 401 and "set-cookie" not in r.headers
        r = await login(client)
        assert r.status_code == 200 and r.json()["ok"] is True and r.json()["expires_at"]
        cookie = r.headers["set-cookie"].lower()
        assert cookie.startswith("autoops_session=")
        assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
        assert "secure" not in cookie  # plain http
        assert "max-age=43200" in cookie  # 12 h default
        me = (await client.get("/auth/me")).json()
        assert me == {"authenticated": True, "auth_enabled": True}


async def test_cookie_secure_behind_https_proxy(secured) -> None:
    async with secured() as client:
        r = await login(client, headers={"X-Forwarded-Proto": "https"})
        assert "secure" in r.headers["set-cookie"].lower()


async def test_protected_vs_public(secured) -> None:
    async with secured() as client:
        for path in ("/incidents", "/projects", "/settings", "/egress", "/stats", "/audit"):
            r = await client.get(path)
            assert r.status_code == 401, path
            assert r.json() == {"detail": "not authenticated"}
        for path in ("/docs", "/redoc", "/openapi.json", "/events/stream"):
            assert (await client.get(path)).status_code == 401, path
        assert (await client.post("/settings/test-llm")).status_code == 401
        assert (await client.post("/egress/redact-preview", json={"text": "x"})).status_code == 401
        # public
        assert (await client.get("/auth/me")).json() == {
            "authenticated": False,
            "auth_enabled": True,
        }
        health = (await client.get("/health")).json()
        assert set(health) == {"status", "version", "auth_required"}
        assert health["auth_required"] is True

        await login(client)
        for path in ("/incidents", "/projects", "/settings", "/egress", "/docs", "/openapi.json"):
            assert (await client.get(path)).status_code == 200, path
        full = (await client.get("/health")).json()
        assert {"status", "version", "docker", "llm", "qdrant", "prometheus"} <= set(full)
        assert full["auth_required"] is True and full["llm_mode"] in ("off", "openai", "local")


async def test_middleware_exposes_state_for_the_health_route(tmp_path) -> None:
    """CORE's /health route reads request.state.authenticated / auth_required."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from autoops.auth import AuthManager, AuthMiddleware

    async def probe(request: Request) -> JSONResponse:
        return JSONResponse({"a": request.state.authenticated, "r": request.state.auth_required})

    sec = SecuritySettings(
        _env_file=None,
        data_dir=tmp_path,
        auth_enabled=True,
        admin_password=PASSWORD,
        secret_key="k" * 40,
    )
    manager = AuthManager(sec)
    app = Starlette(routes=[Route("/api/auth/probe", probe)])
    app.add_middleware(AuthMiddleware, manager=manager)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        assert (await client.get("/api/auth/probe")).json() == {"a": False, "r": True}
        client.cookies.set("autoops_session", manager.issue().token)
        assert (await client.get("/api/auth/probe")).json() == {"a": True, "r": True}


async def test_logout_invalidates_the_cookie(secured) -> None:
    async with secured() as client:
        r = await login(client)
        token = client.cookies["autoops_session"]
        assert (await client.get("/incidents")).status_code == 200
        out = await client.post("/auth/logout")
        assert out.json() == {"ok": True}
        assert "autoops_session" in out.headers["set-cookie"]  # cleared
        assert r.status_code == 200
        client.cookies.clear()
        assert (await client.get("/incidents")).status_code == 401
        # replaying the old cookie after logout does not work either
        client.cookies.set("autoops_session", token)
        assert (await client.get("/incidents")).status_code == 401


async def test_tampered_and_expired_cookies_rejected(secured) -> None:
    async with secured() as client:
        await login(client)
        token = client.cookies["autoops_session"]
        payload, sig = token.split(".")
        client.cookies.clear()
        for bad in (f"{payload}.{sig[::-1]}", f"{payload}x.{sig}", "garbage", ""):
            client.cookies.set("autoops_session", bad)
            assert (await client.get("/incidents")).status_code == 401
    async with secured(session_hours=-0.01) as client:  # already expired when issued
        assert (await login(client)).status_code == 200
        assert (await client.get("/incidents")).status_code == 401
        assert (await client.get("/auth/me")).json()["authenticated"] is False


async def test_session_from_another_key_or_password_is_rejected(secured) -> None:
    async with secured() as one:
        await login(one)
        token = one.cookies["autoops_session"]
    async with secured(admin_password="other password") as two:
        two.cookies.set("autoops_session", token)
        assert (await two.get("/incidents")).status_code == 401


async def test_login_rate_limit(secured) -> None:
    async with secured() as client:
        for _ in range(5):
            assert (await login(client, "bad")).status_code == 401
        r = await login(client, "bad")
        assert r.status_code == 429 and 1 <= int(r.headers["retry-after"]) <= 61
        # even the right password is refused while throttled
        assert (await login(client)).status_code == 429
        assert (await client.get("/incidents")).status_code == 401


async def test_api_token_bearer(secured) -> None:
    async with secured(api_token="tok-" + "a" * 24) as client:
        good = {"Authorization": "Bearer tok-" + "a" * 24}
        assert (await client.get("/incidents", headers=good)).status_code == 200
        assert (await client.get("/settings", headers=good)).status_code == 200
        full = (await client.get("/health", headers=good)).json()
        assert "docker" in full and full["auth_required"] is True
        for bad in ("Bearer nope", "Basic tok-" + "a" * 24, "tok-" + "a" * 24):
            r = await client.get("/incidents", headers={"Authorization": bad})
            assert r.status_code == 401


async def test_no_api_token_configured_means_no_bearer(secured) -> None:
    async with secured() as client:
        r = await client.get("/incidents", headers={"Authorization": "Bearer "})
        assert r.status_code == 401


async def test_webhook_open_without_token_and_gated_with_one(secured) -> None:
    payload = am_payload(project="demo-target", service="redis")
    async with secured() as client:  # WEBHOOK_TOKEN unset -> open
        r = await client.post("/webhooks/alertmanager", json=payload)
        assert r.status_code == 200
    async with secured(webhook_token="whk-secret-123") as client:
        r = await client.post("/webhooks/alertmanager", json=payload)
        assert r.status_code == 401
        r = await client.post(
            "/webhooks/alertmanager", json=payload, headers={"Authorization": "Bearer wrong"}
        )
        assert r.status_code == 401
        r = await client.post(
            "/webhooks/alertmanager", json=payload, headers={"X-AutoOps-Token": "wrong"}
        )
        assert r.status_code == 401
        r = await client.post(
            "/webhooks/alertmanager",
            json=payload,
            headers={"Authorization": "Bearer whk-secret-123"},
        )
        assert r.status_code == 200 and r.json()["received"] == 1
        r = await client.post(
            "/webhooks/generic",
            json={"alertname": "X", "severity": "warning", "project": "demo-target"},
            headers={"X-AutoOps-Token": "whk-secret-123"},
        )
        assert r.status_code in (200, 422)  # past the gate either way
        # the webhook token is not a login: other endpoints stay protected
        r = await client.get("/incidents", headers={"X-AutoOps-Token": "whk-secret-123"})
        assert r.status_code == 401
        r = await client.get("/incidents", headers={"Authorization": "Bearer whk-secret-123"})
        assert r.status_code == 401


async def test_cors_allows_credentials_for_explicit_origins(secured) -> None:
    async with secured() as client:
        origin = "http://localhost:3000"
        pre = await client.options(
            "/incidents",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert pre.status_code == 200
        assert pre.headers["access-control-allow-origin"] == origin
        assert pre.headers["access-control-allow-credentials"] == "true"
        # a 401 still carries the CORS headers, so the browser can read it
        r = await client.get("/incidents", headers={"Origin": origin})
        assert r.status_code == 401
        assert r.headers["access-control-allow-origin"] == origin
        assert r.headers["access-control-allow-credentials"] == "true"
        evil = await client.get("/auth/me", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in evil.headers


async def test_audit_trail_has_no_secrets(secured) -> None:
    async with secured() as client:
        await login(client, "wrong-password-xyz")
        await login(client)
        await client.post("/auth/logout")
        await login(client)
        entries = (await client.get("/audit", params={"limit": 50})).json()
    by_action = {(e["actor"], e["action"]) for e in entries}
    assert {("system", "login_failed"), ("user", "login"), ("user", "logout")} <= by_action
    dumped = str(entries)
    assert "wrong-password-xyz" not in dumped and PASSWORD not in dumped


async def test_auth_disabled_behaves_like_v1(settings_factory, registry, tmp_path) -> None:
    sec = SecuritySettings(_env_file=None, data_dir=tmp_path / "d2", auth_enabled=False)
    overrides = Overrides(
        docker=FakeDocker.for_profile(registry.get("demo-target")),  # type: ignore[arg-type]
        prometheus=FakePrometheus().tool(),
        qdrant=AsyncQdrantClient(":memory:"),
        http=FakeHTTP().client(),
    )
    app = create_app(settings_factory(), overrides, sec)
    assert not (tmp_path / "d2").exists()  # nothing generated
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api"
        ) as client:
            assert (await client.get("/incidents")).status_code == 200
            assert (await client.get("/docs")).status_code == 200
            health = (await client.get("/health")).json()
            assert {"status", "version", "docker", "llm", "qdrant", "prometheus"} <= set(health)
            me = (await client.get("/auth/me")).json()
            assert me["auth_enabled"] is False
            assert (await login(client, "anything")).status_code == 200


def test_sse_with_session_cookie_over_http(settings_factory, registry, tmp_path) -> None:
    app = _app(
        settings_factory,
        registry,
        tmp_path / "data",
        {"admin_password": PASSWORD, "secret_key": "k" * 40},
        sse_ping_seconds=0.05,
    )
    with TestClient(app, base_url="http://testserver/api") as client:
        origin = {"Origin": "http://localhost:3000"}
        with client.stream("GET", "/events/stream", headers=origin) as r:
            assert r.status_code == 401
        assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 200
        with client.stream("GET", "/events/stream", headers=origin) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            assert r.headers["access-control-allow-credentials"] == "true"
            assert r.headers["access-control-allow-origin"] == origin["Origin"]
            lines = r.iter_lines()
            assert next(lines) == "event: ping"
        client.cookies.clear()
        with client.stream("GET", "/events/stream") as r:
            assert r.status_code == 401


async def test_git_webhook_needs_no_login_or_webhook_token(
    settings_factory, registry, tmp_path
) -> None:
    """POST /webhooks/git verifies the Git host's own signature; neither the instance login nor
    the generic webhook token may block it (GitHub cannot send a bearer token)."""
    import hashlib
    import hmac

    app = _app(
        settings_factory,
        registry,
        tmp_path / "data",
        {"admin_password": PASSWORD, "secret_key": "k" * 40, "webhook_token": "wt"},
        git_webhook_secret="s3cret",
    )
    body = b"{}"
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test/api") as client:
            r = await client.post(
                "/webhooks/git",
                content=body,
                headers={"x-github-event": "ping", "x-hub-signature-256": sig},
            )
            assert r.status_code == 200 and r.json()["merged"] is False
            forged = await client.post(
                "/webhooks/git",
                content=body,
                headers={"x-github-event": "ping", "x-hub-signature-256": "sha256=00"},
            )
            assert forged.status_code == 401
            # the generic webhook still needs its token
            assert (await client.post("/webhooks/generic", json={})).status_code == 401
