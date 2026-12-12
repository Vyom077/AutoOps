from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from autoops import __version__
from autoops.api.dashboard import mount_dashboard
from autoops.api.routes import (
    actions,
    audit,
    catalog,
    chaos,
    deployments,
    egress,
    events,
    health,
    incidents,
    postmortems,
    projects,
    stats,
    webhooks,
)
from autoops.api.routes import (
    auth as auth_routes,
)
from autoops.api.routes import settings as settings_routes
from autoops.auth import AuthManager, AuthMiddleware
from autoops.config import Settings, get_settings
from autoops.egress import EgressRecorder, set_recorder
from autoops.security_config import SecuritySettings
from autoops.services import Overrides, Services

log = logging.getLogger("autoops")


def create_app(
    settings: Settings | None = None,
    overrides: Overrides | None = None,
    security: SecuritySettings | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    security = security or SecuritySettings()
    auth = AuthManager(security)
    set_recorder(EgressRecorder(redact_ips=security.redact_ips))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = Services.build(settings, overrides)
        app.state.services = services
        app.state.settings = settings
        await services.start()
        try:
            yield
        finally:
            await services.stop()

    app = FastAPI(
        title="AutoOps",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
    )
    app.state.auth = auth
    app.state.security = security
    app.add_middleware(AuthMiddleware, manager=auth)
    app.add_middleware(  # added last = outermost: preflights and 401s still carry CORS headers
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for module in (
        auth_routes,
        egress,
        actions,
        audit,
        health,
        webhooks,
        incidents,
        events,
        projects,
        settings_routes,
        postmortems,
        stats,
        chaos,
        catalog,
        deployments,
    ):
        app.include_router(module.router, prefix="/api")
    # also at the root: external tools are configured with these webhook URLs, and monitors
    # (and older installers) poll /health
    for module in (health, webhooks):
        app.include_router(module.router, include_in_schema=False)
    if not mount_dashboard(app):
        log.info("dashboard not built: serving the API only")
    return app
