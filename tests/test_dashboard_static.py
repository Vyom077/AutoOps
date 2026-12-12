"""One process serves the exported dashboard and the API: files are public and cannot escape the
export directory, the API under /api stays protected, and the old root URLs keep working."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi.routing import APIRoute

from autoops.api.main import create_app
from autoops.security_config import SecuritySettings

PAGES = ["index", "login", "404", "incidents", "incidents/view", "projects/view", "projects/new"]
WEBHOOK = {"name": "T", "severity": "warning", "summary": "s"}


@pytest.fixture
def export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "out"
    for page in PAGES:
        path = root / f"{page}.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"<html>{page}</html>")
    (root / "_next" / "static").mkdir(parents=True)
    (root / "_next" / "static" / "app.js").write_text("js")
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    monkeypatch.setenv("AUTOOPS_DASHBOARD_DIR", str(root))
    return root


@pytest.fixture
def serve(settings_factory, tmp_path):
    @asynccontextmanager
    async def build(**sec):
        security = SecuritySettings(
            _env_file=None,
            data_dir=tmp_path / "data",
            auth_enabled=True,
            admin_password="correct horse battery staple",
            secret_key="k" * 40,
            **sec,
        )
        app = create_app(settings_factory(), None, security)
        # no lifespan: nothing below needs the services
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            client.app = app  # type: ignore[attr-defined]
            yield client

    return build


async def test_pages_and_assets_are_public(export, serve) -> None:
    async with serve() as client:
        for url, body in (
            ("/", "index"),
            ("/login?next=%2F", "login"),
            ("/incidents", "incidents"),
            ("/incidents/view?id=abc", "incidents/view"),
            ("/projects/new", "projects/new"),
        ):
            r = await client.get(url)
            assert (r.status_code, r.text) == (200, f"<html>{body}</html>"), url
        asset = await client.get("/_next/static/app.js")
        assert asset.headers["content-type"].startswith("text/javascript")
        assert "immutable" in asset.headers["cache-control"]
        assert (await client.head("/incidents")).status_code == 200
        missing = await client.get("/nope")
        assert missing.status_code == 404 and "404" in missing.text


async def test_old_deep_links_redirect(export, serve) -> None:
    async with serve() as client:
        r = await client.get("/incidents/abc-1?mock=1")
        assert r.headers["location"] == "/incidents/view?id=abc-1&mock=1"
        r = await client.get("/projects/acme%2Fshop")
        assert r.headers["location"] == "/projects/view?name=acme%2Fshop"
        assert (await client.get("/incidents/abc-1.txt")).status_code == 404


async def test_api_stays_protected(export, serve) -> None:
    async with serve() as client:
        for url in ("/api/incidents", "/api/settings", "/api/docs", "/api/openapi.json"):
            r = await client.get(url)
            assert r.status_code == 401, url
        assert (await client.get("/api/events/stream")).status_code == 401
        assert (await client.post("/incidents/manual", json={})).status_code == 401
        assert (await client.get("/api/auth/me")).json()["authenticated"] is False


@pytest.mark.parametrize(
    "url",
    [
        "/../secret.txt",
        "/%2e%2e/secret.txt",
        "/_next/%2e%2e/%2e%2e/secret.txt",
        "/..%5Csecret.txt",
        "//secret.txt",
        "/C:%5Csecret.txt",
    ],
)
async def test_no_path_traversal(export, serve, url) -> None:
    async with serve() as client:
        r = await client.get(url)
        assert "TOPSECRET" not in r.text


async def test_old_and_new_webhook_urls_need_the_token(export, serve) -> None:
    async with serve(webhook_token="wt") as client:
        for url in ("/webhooks/generic", "/api/webhooks/generic"):
            r = await client.post(url, json=WEBHOOK)
            assert r.status_code == 401 and r.json() == {"detail": "invalid webhook token"}, url


async def test_every_route_is_under_api_or_a_known_public_path(export, serve) -> None:
    async with serve() as client:
        schema = client.app.openapi()["paths"]
        assert schema and all(p.startswith("/api/") for p in schema)
        for route in client.app.routes:
            if isinstance(route, APIRoute) and not route.path.startswith("/api/"):
                assert route.path == "/health" or route.path.startswith("/webhooks/"), route.path


async def test_api_works_without_a_built_dashboard(tmp_path, monkeypatch, serve) -> None:
    monkeypatch.setenv("AUTOOPS_DASHBOARD_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr("autoops.api.dashboard._DEFAULT_DIR", tmp_path / "missing")
    async with serve() as client:
        assert (await client.get("/")).status_code == 404
        assert (await client.get("/api/incidents")).status_code == 401
