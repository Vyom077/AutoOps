"""Service health probing: HTTP health endpoints plus Docker state/healthcheck."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from autoops.profiles import Service
from autoops.tools.docker import DockerAPI


@dataclass
class HealthResult:
    ok: bool
    detail: str
    status_code: int | None = None
    latency_ms: float | None = None
    body: str = ""
    # why no HTTP answer arrived: "dns" (name does not resolve from AutoOps), "refused",
    # "timeout" or "other"; None when the server answered
    error_kind: str | None = None


_DNS_HINTS = (
    "name or service not known",
    "temporary failure in name resolution",
    "nodename nor servname",
    "getaddrinfo failed",
    "no address associated",
    "name resolution",
)


def error_kind(exc: BaseException) -> str:
    """Classify a failed HTTP probe so callers can tell 'cannot reach it' from 'it is broken'."""
    text = str(exc).lower()
    chain = exc.__cause__ or exc.__context__
    if chain is not None:
        text += " " + str(chain).lower()
    if any(hint in text for hint in _DNS_HINTS):
        return "dns"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if "refused" in text:
        return "refused"
    return "other"


class HealthProber:
    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 3.0):
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def probe_http(self, url: str, timeout: float | None = None) -> HealthResult:
        start = time.perf_counter()
        try:
            r = await (
                self._client.get(url) if timeout is None else self._client.get(url, timeout=timeout)
            )
        except httpx.HTTPError as exc:
            return HealthResult(
                False,
                f"GET {url} failed: {exc.__class__.__name__}: {exc}",
                error_kind=error_kind(exc),
            )
        latency = (time.perf_counter() - start) * 1000
        body = r.text[:1000]
        ok = 200 <= r.status_code < 400
        return HealthResult(
            ok, f"GET {url} -> {r.status_code}", r.status_code, round(latency, 1), body
        )

    async def probe_service(self, docker: DockerAPI | None, service: Service) -> HealthResult:
        """Healthy = container running, not docker-unhealthy, and HTTP health OK (if any)."""
        details: list[str] = []
        if docker is not None:
            info = await docker.container_info(service.container)
            if info is None:
                return HealthResult(False, f"container {service.container} is missing")
            details.append(f"container {info.state}, health {info.health}")
            if info.state != "running":
                return HealthResult(False, "; ".join(details))
            if info.health == "unhealthy":
                return HealthResult(False, "; ".join(details))
        if service.health:
            http = await self.probe_http(service.health)
            details.append(http.detail)
            return HealthResult(
                http.ok, "; ".join(details), http.status_code, http.latency_ms, http.body
            )
        return HealthResult(True, "; ".join(details) or "no health check configured")
