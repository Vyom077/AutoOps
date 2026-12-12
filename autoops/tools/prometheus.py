"""Prometheus HTTP API helpers and the standard per-service-type PromQL queries."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

log = logging.getLogger(__name__)


class PrometheusError(RuntimeError):
    pass


@dataclass
class Series:
    labels: dict[str, str]
    points: list[tuple[datetime, float]] = field(default_factory=list)

    @property
    def last(self) -> float | None:
        return self.points[-1][1] if self.points else None

    @property
    def max(self) -> float | None:
        values = [v for _, v in self.points if not math.isnan(v)]
        return max(values) if values else None

    def sparkline(self) -> list[dict[str, Any]]:
        return [{"t": t.isoformat(), "v": v} for t, v in self.points if not math.isnan(v)]


@dataclass(frozen=True)
class StandardQuery:
    name: str
    promql: str
    unit: str = ""
    # value above which the metric is considered abnormal (None = informational)
    threshold: float | None = None


def _sel(project: str, service: str) -> str:
    return f'project="{project}", service="{service}"'


def standard_queries(
    service_type: str, project: str, service: str, container: str
) -> list[StandardQuery]:
    """PromQL a metrics agent runs for a service, by type. Container queries use cAdvisor."""
    s = _sel(project, service)
    queries: list[StandardQuery] = [
        StandardQuery("scrape target up", f"max(up{{{s}}})"),
        StandardQuery(
            "container memory (working set)",
            f'max(container_memory_working_set_bytes{{name="{container}"}})',
            "bytes",
        ),
        StandardQuery(
            "container CPU (cores)",
            f'sum(rate(container_cpu_usage_seconds_total{{name="{container}"}}[1m]))',
            "cores",
        ),
    ]
    if service_type in ("app", "api", "backend", "frontend"):
        queries += [
            StandardQuery(
                "request rate (req/s)", f"sum(rate(http_requests_total{{{s}}}[1m]))", "req/s"
            ),
            StandardQuery(
                "5xx error ratio",
                f'sum(rate(http_requests_total{{{s}, status=~"5.."}}[1m]))'
                f" / sum(rate(http_requests_total{{{s}}}[1m]))",
                "ratio",
                0.2,
            ),
            StandardQuery(
                "p95 latency (s)",
                "histogram_quantile(0.95, sum by (le) "
                f"(rate(http_request_duration_seconds_bucket{{{s}}}[1m])))",
                "s",
                1.0,
            ),
        ]
    elif service_type == "redis":
        queries += [
            StandardQuery("redis up", f"max(redis_up{{{s}}})"),
            StandardQuery(
                "redis memory used / maxmemory",
                f"max(redis_memory_used_bytes{{{s}}}) / max(redis_memory_max_bytes{{{s}}} > 0)",
                "ratio",
                0.9,
            ),
            StandardQuery("redis connected clients", f"max(redis_connected_clients{{{s}}})"),
            StandardQuery(
                "redis rejected connections (/s)",
                f"sum(rate(redis_rejected_connections_total{{{s}}}[1m]))",
            ),
        ]
    elif service_type == "postgres":
        queries += [
            StandardQuery("postgres up", f"max(pg_up{{{s}}})"),
            StandardQuery(
                "postgres connections / max_connections",
                f"sum(pg_stat_activity_count{{{s}}}) / max(pg_settings_max_connections{{{s}}})",
                "ratio",
                0.8,
            ),
            StandardQuery("postgres connections", f"sum(pg_stat_activity_count{{{s}}})"),
        ]
    elif service_type == "mysql":
        queries += [
            StandardQuery("mysql up", f"max(mysql_up{{{s}}})"),
            StandardQuery(
                "mysql connections / max_connections",
                f"max(mysql_global_status_threads_connected{{{s}}}) "
                f"/ max(mysql_global_variables_max_connections{{{s}}})",
                "ratio",
                0.8,
            ),
            StandardQuery(
                "mysql threads running", f"max(mysql_global_status_threads_running{{{s}}})"
            ),
        ]
    elif service_type == "mongo":
        queries += [
            StandardQuery("mongodb up", f"max(mongodb_up{{{s}}})"),
            StandardQuery(
                "mongodb connections (current)",
                f'max(mongodb_connections{{{s}, state="current"}})',
            ),
            StandardQuery(
                "mongodb connections used / total",
                f'max(mongodb_connections{{{s}, state="current"}}) / '
                f'(max(mongodb_connections{{{s}, state="current"}}) '
                f'+ max(mongodb_connections{{{s}, state="available"}}))',
                "ratio",
                0.8,
            ),
        ]
    return queries


# Metric checks the verifier uses for well-known alerts: (promql, healthy if value <= max).
RECOVERY_CHECKS: dict[str, tuple[str, float]] = {
    "RedisMemoryHigh": (
        "max(redis_memory_used_bytes{{{s}}}) / max(redis_memory_max_bytes{{{s}}} > 0)",
        0.9,
    ),
    "PostgresConnectionsHigh": (
        "sum(pg_stat_activity_count{{{s}}}) / max(pg_settings_max_connections{{{s}}})",
        0.8,
    ),
    "MySQLConnectionsHigh": (
        "max(mysql_global_status_threads_connected{{{s}}}) "
        "/ max(mysql_global_variables_max_connections{{{s}}})",
        0.8,
    ),
    "MongoConnectionsHigh": (
        'max(mongodb_connections{{{s}, state="current"}}) / '
        '(max(mongodb_connections{{{s}, state="current"}}) '
        '+ max(mongodb_connections{{{s}, state="available"}}))',
        0.8,
    ),
    "HighErrorRate": (
        'sum(rate(http_requests_total{{{s}, status=~"5.."}}[1m]))'
        " / sum(rate(http_requests_total{{{s}}}[1m]))",
        0.2,
    ),
}


def hot_path_queries(project: str, service: str, window: str = "2m") -> dict[str, str]:
    """Per-route queries that point at the endpoint behind a latency / error-rate alert."""
    s = _sel(project, service)
    return {
        "p95_latency_s": (
            "histogram_quantile(0.95, sum by (path, le) "
            f"(rate(http_request_duration_seconds_bucket{{{s}}}[{window}])))"
        ),
        "errors_per_s": (
            f'sum by (path) (rate(http_requests_total{{{s}, status=~"5.."}}[{window}]))'
        ),
    }


def recovery_check(alert_name: str, project: str, service: str) -> tuple[str, float] | None:
    spec = RECOVERY_CHECKS.get(alert_name)
    if spec is None:
        return None
    promql, limit = spec
    return promql.format(s=_sel(project, service)), limit


class PrometheusTool:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None, timeout: float = 5):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def ready(self) -> bool:
        try:
            r = await self._client.get(f"{self.base_url}/-/ready")
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def _api(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            r = await self._client.get(f"{self.base_url}/api/v1/{path}", params=params)
        except httpx.HTTPError as exc:
            raise PrometheusError(f"prometheus unreachable: {exc}") from exc
        try:
            body = r.json()
        except ValueError as exc:
            raise PrometheusError(f"bad prometheus response ({r.status_code})") from exc
        if body.get("status") != "success":
            raise PrometheusError(body.get("error") or f"query failed ({r.status_code})")
        return body["data"]

    async def query(self, promql: str, at: datetime | None = None) -> list[Series]:
        params: dict[str, Any] = {"query": promql}
        if at is not None:
            params["time"] = at.timestamp()
        data = await self._api("query", params)
        out = []
        for item in data.get("result") or []:
            if "value" in item:
                ts, value = item["value"]
                out.append(
                    Series(
                        item.get("metric") or {},
                        [(datetime.fromtimestamp(float(ts), UTC), float(value))],
                    )
                )
        return out

    async def query_value(self, promql: str) -> float | None:
        series = await self.query(promql)
        values = [s.last for s in series if s.last is not None and not math.isnan(s.last)]
        return max(values) if values else None

    async def query_range(
        self,
        promql: str,
        start: datetime,
        end: datetime | None = None,
        step: timedelta = timedelta(seconds=15),
    ) -> list[Series]:
        end = end or datetime.now(UTC)
        data = await self._api(
            "query_range",
            {
                "query": promql,
                "start": start.timestamp(),
                "end": end.timestamp(),
                "step": max(1, int(step.total_seconds())),
            },
        )
        out = []
        for item in data.get("result") or []:
            points = [
                (datetime.fromtimestamp(float(ts), UTC), float(v))
                for ts, v in item.get("values") or []
            ]
            out.append(Series(item.get("metric") or {}, points))
        return out

    async def firing_alerts(
        self, alert_name: str, project: str | None = None, service: str | None = None
    ) -> int:
        selectors = [f'alertname="{alert_name}"', 'alertstate="firing"']
        if project:
            selectors.append(f'project="{project}"')
        if service:
            selectors.append(f'service="{service}"')
        series = await self.query(f"ALERTS{{{', '.join(selectors)}}}")
        return len(series)
