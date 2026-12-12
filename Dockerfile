# AutoOps image (linux/amd64 + linux/arm64): API and dashboard in one Python process.
#
# Runs as root ON PURPOSE: AutoOps reads logs and runs allowlisted fixes through the host's
# /var/run/docker.sock, whose group id differs on every host. A fixed non-root user could not open
# it, and mapping a host gid at install time would break the one-command install. Whoever can talk
# to that socket is root-equivalent on the host anyway, so the real protection is the login and the
# loopback-only port binding in deploy/docker-compose.yml, not the container user.
#
# The dashboard is plain static files, so build it once on the build machine for every platform.
FROM --platform=$BUILDPLATFORM node:26-alpine AS dashboard
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard ./
RUN npm run build

# Python stays on the version the lockfile was resolved and tested with (uv.lock supports >= 3.12).
FROM python:3.14.10-slim AS build

RUN pip install --no-cache-dir uv==0.13.6
WORKDIR /app
# No uv cache and a non-editable install: the final image gets ONLY the finished virtualenv (the
# build tool and its ~230 MB download cache stay behind in this stage).
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_NO_CACHE=1

# Dependencies first (cached until the lockfile changes), then the project itself.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY autoops ./autoops
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.14.10-slim
WORKDIR /app
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1
COPY --from=build /opt/venv /opt/venv

# Generic seed knowledge (past postmortems) is baked in so the lite install needs no bind mounts.
# A customer install starts with NO projects and NO chaos scenarios (those belong to the demo shop:
# see deploy/docker-compose.demo.yml). Override the paths with AUTOOPS_PROJECTS_DIR /
# AUTOOPS_KNOWLEDGE_DIR / AUTOOPS_CHAOS_DIR to use your own.
COPY knowledge ./knowledge
COPY --from=dashboard /app/out ./dashboard
RUN mkdir -p /app/projects /app/chaos/scenarios

# Everything stateful (SQLite, embedded Qdrant, generated secret + admin password) lives in /data.
ENV AUTOOPS_DATA_DIR=/data \
    AUTOOPS_PROJECTS_DIR=/app/projects \
    AUTOOPS_KNOWLEDGE_DIR=/app/knowledge/postmortems \
    AUTOOPS_CHAOS_DIR=/app/chaos/scenarios \
    AUTOOPS_DASHBOARD_DIR=/app/dashboard
RUN mkdir -p /data
VOLUME /data

ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=unknown
ENV AUTOOPS_BUILD_VERSION=${VERSION}
LABEL org.opencontainers.image.title="AutoOps" \
      org.opencontainers.image.description="Self-hosted AI on-call engineer for Docker Compose projects" \
      org.opencontainers.image.source="https://github.com/Vyom077/autoops" \
      org.opencontainers.image.url="https://github.com/Vyom077/autoops" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
CMD ["python", "-m", "autoops"]
