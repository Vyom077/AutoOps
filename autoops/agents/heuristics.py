"""Deterministic analysis used when no LLM is available (and as hints for the LLM).

Everything here is pure: evidence dictionaries in, decisions out.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from autoops.profiles import ProjectProfile


@dataclass(frozen=True)
class Signature:
    id: str
    pattern: re.Pattern[str]
    service_type: str | None  # the service type it implicates (None = the service itself)
    category: str
    description: str


def _re(p: str) -> re.Pattern[str]:
    return re.compile(p, re.IGNORECASE)


SIGNATURES: list[Signature] = [
    Signature(
        "redis_oom",
        _re(r"OOM command not allowed|used memory > 'maxmemory'"),
        "redis",
        "resource_exhaustion",
        "Redis rejects writes: maxmemory reached (OOM command not allowed)",
    ),
    Signature(
        "redis_unreachable",
        _re(
            r"error \d+ connecting to [\w.-]*redis|redis\.exceptions\.ConnectionError|"
            r"redis[^\n]{0,80}connection refused|connection refused[^\n]{0,80}6379|"
            r"connecting to redis|:6379[^\n]{0,40}(refused|unreachable|timed out)"
        ),
        "redis",
        "dependency_down",
        "Cannot connect to Redis",
    ),
    Signature(
        "pg_too_many",
        _re(r"too many clients|remaining connection slots are reserved|TooManyConnectionsError"),
        "postgres",
        "resource_exhaustion",
        "Postgres connection slots exhausted (too many clients)",
    ),
    Signature(
        "pg_unreachable",
        _re(
            r"could not connect to server|connection to server at [^\n]* failed|"
            r"postgres[^\n]{0,80}connection refused|connection refused[^\n]{0,80}5432|"
            r"CannotConnectNowError|the database system is (starting up|shutting down)"
        ),
        "postgres",
        "dependency_down",
        "Cannot connect to Postgres",
    ),
    Signature(
        "mysql_too_many",
        _re(r"too many connections|ERROR 1040|max_connections|Too many connections"),
        "mysql",
        "resource_exhaustion",
        "MySQL connection slots exhausted (too many connections)",
    ),
    Signature(
        "mysql_unreachable",
        _re(
            r"can'?t connect to (local )?mysql server|mysql[^\n]{0,80}connection refused|"
            r"connection refused[^\n]{0,80}3306|\(2002\)|\(2003\)|"
            r"lost connection to mysql server|mysql server has gone away|"
            r"mariadb[^\n]{0,80}connection refused"
        ),
        "mysql",
        "dependency_down",
        "Cannot connect to MySQL",
    ),
    Signature(
        "mongo_unreachable",
        _re(
            r"MongoServerSelectionError|ServerSelectionTimeoutError|NoServers|"
            r"mongo[^\n]{0,80}connection refused|connection refused[^\n]{0,80}27017|"
            r"MongoNetworkError|MongoNotConnectedError"
        ),
        "mongo",
        "dependency_down",
        "Cannot connect to MongoDB",
    ),
    Signature(
        "mongo_connections",
        _re(
            r"too many open files|connection refused[^\n]{0,40}maxIncomingConnections|"
            r"connection pool [^\n]{0,40}(exhausted|timed out)|WaitQueueTimeoutError"
        ),
        "mongo",
        "resource_exhaustion",
        "MongoDB connections / file descriptors exhausted",
    ),
    Signature(
        "qdrant_unreachable",
        _re(r"qdrant[^\n]{0,80}(connection refused|connecterror|unreachable)"),
        "qdrant",
        "dependency_down",
        "Cannot connect to Qdrant",
    ),
    Signature(
        "oom",
        _re(r"\bout of memory\b|MemoryError|Killed process|oom-kill"),
        None,
        "resource_exhaustion",
        "Process ran out of memory",
    ),
    Signature(
        "config_error",
        _re(
            r"environment variable [^\n]* (is )?(not set|missing)|invalid configuration|"
            r"KeyError: '[A-Z][A-Z0-9_]+'"
        ),
        None,
        "config",
        "Configuration error at startup",
    ),
    Signature(
        # a value read back from a cache cannot be decoded: a corrupted / poisoned cache entry
        "cache_corrupt",
        _re(
            r"\b(json|pickle|msgpack|orjson|marshal)\.loads?\([^)\n]*\b(cache|cached|redis)\w*|"
            r"\b(cache|cached|redis)\w*[^\n]{0,40}(JSONDecodeError|UnpicklingError|decode error)"
        ),
        "redis",
        "data_corruption",
        "Values read from the cache cannot be decoded (corrupted cache entry)",
    ),
    Signature(
        "traceback",
        _re(r"Traceback \(most recent call last\)|Exception in ASGI application"),
        None,
        "code_bug",
        "Unhandled exception (stack trace) in application code",
    ),
]

_HEALTH_DEP = re.compile(
    r'"(postgres|mysql|mariadb|mongo|mongodb|redis|qdrant)"\s*:\s*"error', re.IGNORECASE
)
_DEP_TYPE = {"mariadb": "mysql", "mongodb": "mongo"}  # health-check name -> service type
_LOG_ERROR = re.compile(
    r"\b\w*(error|exception)\b|\b(fatal|critical|traceback|refused|panic)\b", re.IGNORECASE
)
_LOG_CRITICAL = re.compile(
    r"Traceback \(most recent call last\)|\bpanic\b|\bfatal\b|Exception in ASGI application",
    re.IGNORECASE,
)
_HTTP_5XX = re.compile(r'" 5\d\d\b|\bstatus[=:]\s*5\d\d\b')


def is_error_line(line: str) -> bool:
    """Does this log line look like an error? (shared with the log-burst detector)"""
    return bool(_LOG_ERROR.search(line))


def is_critical_line(line: str) -> bool:
    """A traceback / panic / fatal marker: an error burst containing one is critical."""
    return bool(_LOG_CRITICAL.search(line))


def service_by_type(profile: ProjectProfile | None, service_type: str) -> str | None:
    if profile is None:
        return None
    names = profile.services_of_type(service_type)
    return names[0] if names else None


def scan_logs(
    lines: list[str], service: str, profile: ProjectProfile | None
) -> tuple[list[dict[str, Any]], int, int]:
    """Return (signals, error_line_count, http_5xx_count) for one service's log lines."""
    found: dict[str, dict[str, Any]] = {}
    errors = 0
    http_5xx = 0
    for line in lines:
        if _LOG_ERROR.search(line):
            errors += 1
        if _HTTP_5XX.search(line):
            http_5xx += 1
        for sig in SIGNATURES:
            if sig.pattern.search(line):
                target = (
                    service_by_type(profile, sig.service_type) or sig.service_type
                    if sig.service_type
                    else service
                )
                key = f"{sig.id}:{target}"
                if key in found:
                    found[key]["count"] += 1
                else:
                    found[key] = {
                        "id": sig.id,
                        "service": target,
                        "seen_in": service,
                        "category": sig.category,
                        "description": sig.description,
                        "line": line.strip()[:400],
                        "count": 1,
                    }
    return list(found.values()), errors, http_5xx


def health_signals(body: str, profile: ProjectProfile | None, seen_in: str) -> list[dict[str, Any]]:
    out = []
    found = {m.group(1).lower() for m in _HEALTH_DEP.finditer(body or "")}
    deps = {_DEP_TYPE.get(d, d) for d in found}
    for dep in sorted(deps):
        out.append(
            {
                "id": f"{dep}_unreachable",
                "service": service_by_type(profile, dep) or dep,
                "seen_in": seen_in,
                "category": "dependency_down",
                "description": f"{seen_in} health check reports {dep} failing",
                "line": body[:400],
                "count": 1,
            }
        )
    return out


def cluster_errors(lines: list[str], limit: int = 5) -> list[tuple[str, int]]:
    """Group error lines by a normalized template (numbers/ids/timestamps stripped)."""
    counts: dict[str, tuple[str, int]] = {}
    for line in lines:
        if not _LOG_ERROR.search(line):
            continue
        body = re.sub(r"^\S*\d{4}-\d\d-\d\dT\S+\s*", "", line.strip())
        template = re.sub(r"\b[0-9a-f]{8,}\b|\d+(\.\d+)?", "#", body)[:160]
        example, n = counts.get(template, (body, 0))
        counts[template] = (example, n + 1)
    ranked = sorted(counts.values(), key=lambda x: x[1], reverse=True)
    return ranked[:limit]


# --------------------------------------------------------------------------------------
# Offline RCA
# --------------------------------------------------------------------------------------

_ALERT_RULES: dict[str, tuple[str, str]] = {
    # alert -> (implicated service type or "self", category)
    "RedisMemoryHigh": ("redis", "resource_exhaustion"),
    "RedisDown": ("redis", "dependency_down"),
    "PostgresDown": ("postgres", "dependency_down"),
    "PostgresConnectionsHigh": ("postgres", "resource_exhaustion"),
    "MySQLDown": ("mysql", "dependency_down"),
    "MySQLConnectionsHigh": ("mysql", "resource_exhaustion"),
    "MongoDown": ("mongo", "dependency_down"),
    "MongoConnectionsHigh": ("mongo", "resource_exhaustion"),
    "ContainerOOMKilled": ("self", "resource_exhaustion"),
    "ContainerMemoryHigh": ("self", "resource_exhaustion"),
    "ContainerDied": ("self", "crash"),
    "ContainerUnhealthy": ("self", "crash"),
    "ServiceDown": ("self", "crash"),
    # built-in detectors: the container's state decides crash vs dependency (see offline_rca)
    "HealthProbeFailing": ("self", "crash"),
}

_ROOT_CAUSE_TEXT = {
    ("redis", "resource_exhaustion"): (
        "Redis reached its maxmemory limit (noeviction), so writes fail with OOM errors."
    ),
    ("postgres", "resource_exhaustion"): (
        "Postgres ran out of connection slots; idle connections are holding max_connections."
    ),
    ("mysql", "resource_exhaustion"): (
        "MySQL ran out of connection slots; idle connections are holding max_connections."
    ),
    ("mongo", "resource_exhaustion"): (
        "MongoDB is out of connections or file descriptors; slow operations are piling up."
    ),
}


def _state_of(changes: dict[str, Any], service: str | None) -> dict[str, Any]:
    return (changes.get("containers") or {}).get(service or "", {}) if service else {}


def offline_rca(
    *,
    alert_name: str,
    service: str | None,
    profile: ProjectProfile | None,
    logs: dict[str, Any],
    metrics: dict[str, Any],
    changes: dict[str, Any],
    knowledge: dict[str, Any],
) -> dict[str, Any]:
    """Deterministic root cause from collected evidence. Returns an RCA dict (no refs)."""
    signals: list[dict[str, Any]] = list(logs.get("signals") or [])
    anomalies: list[dict[str, Any]] = list(metrics.get("anomalies") or [])
    reasons: list[str] = []
    category = "unknown"
    affected: list[str] = []
    confidence = 0.3

    def pick(svc: str | None, cat: str, conf: float, why: str) -> None:
        nonlocal category, affected, confidence
        category, confidence = cat, conf
        affected = [s for s in [svc] if s]
        reasons.append(why)

    rule = _ALERT_RULES.get(alert_name)
    by_id = {s["id"]: s for s in signals}

    hot = metrics.get("hot_paths") or {}
    hot_slow = (hot.get("p95_latency_s") or [None])[0]
    hot_err = (hot.get("errors_per_s") or [None])[0]
    resource_pressure = any(
        a.get("service") != service or "latency" not in a.get("name", "") for a in anomalies
    )
    redis_svc = service_by_type(profile, "redis")
    pg_svc = service_by_type(profile, "postgres")
    mysql_svc = service_by_type(profile, "mysql")
    mongo_svc = service_by_type(profile, "mongo")
    anomalous = {a.get("service") for a in anomalies}
    own_state = _state_of(changes, service)

    # 0. the alerting container itself is down: direct evidence beats any log signature
    #    (logs may still contain errors from an earlier, already-fixed incident).
    if alert_name == "ContainerOOMKilled":
        pick(
            service,
            "resource_exhaustion",
            0.9,
            "The kernel OOM-killed the container: it hit its memory limit.",
        )
    elif rule and rule[0] == "self" and own_state.get("state") not in (None, "running"):
        if own_state.get("oom_killed"):
            pick(service, "resource_exhaustion", 0.85, "The container was OOM-killed.")
        else:
            why = f"{alert_name}: {service} container is {own_state.get('state')}"
            if own_state.get("exit_code") not in (None, 0):
                why += f" (exit code {own_state['exit_code']})"
            pick(service, "crash", 0.85, why + ".")
    # 1. resource exhaustion of a datastore: the alert itself, or a log signature that is
    #    corroborated by a live metric anomaly on that datastore (stale log lines alone are
    #    not enough).
    elif alert_name == "RedisMemoryHigh" or ("redis_oom" in by_id and redis_svc in anomalous):
        svc = by_id.get("redis_oom", {}).get("service") or redis_svc
        pick(svc, "resource_exhaustion", 0.9, "Redis OOM errors / memory above maxmemory.")
    elif alert_name == "PostgresConnectionsHigh" or (
        "pg_too_many" in by_id and pg_svc in anomalous
    ):
        svc = by_id.get("pg_too_many", {}).get("service") or pg_svc
        pick(svc, "resource_exhaustion", 0.85, "Postgres connections near max_connections.")
    elif alert_name == "MySQLConnectionsHigh" or (
        "mysql_too_many" in by_id and mysql_svc in anomalous
    ):
        svc = by_id.get("mysql_too_many", {}).get("service") or mysql_svc
        pick(svc, "resource_exhaustion", 0.85, "MySQL connections near max_connections.")
    elif alert_name == "MongoConnectionsHigh" or (
        "mongo_connections" in by_id and mongo_svc in anomalous
    ):
        svc = by_id.get("mongo_connections", {}).get("service") or mongo_svc
        pick(svc, "resource_exhaustion", 0.8, "MongoDB connections / slow operations piling up.")
    # 2. a dependency is down
    elif rule and rule[1] == "dependency_down":
        svc = service_by_type(profile, rule[0]) or service
        state = _state_of(changes, svc).get("state")
        conf = 0.9 if state and state != "running" else 0.75
        pick(svc, "dependency_down", conf, f"{alert_name}: {rule[0]} is not reachable.")
    elif any(s["category"] == "dependency_down" for s in signals):
        dep = next(s for s in signals if s["category"] == "dependency_down")
        state = _state_of(changes, dep["service"]).get("state")
        conf = 0.85 if state and state != "running" else 0.7
        pick(dep["service"], "dependency_down", conf, dep["description"] + ".")
    # 3. bad deploy: image changed shortly before the incident
    elif changes.get("image_changed"):
        pick(service, "bad_deploy", 0.7, "The service image changed shortly before the incident.")
    # 4. container-level failures
    elif _state_of(changes, service).get("oom_killed") or "oom" in by_id:
        pick(service, "resource_exhaustion", 0.8, "The container was OOM-killed.")
    elif alert_name == "ContainerMemoryHigh":
        pick(service, "resource_exhaustion", 0.6, "Container memory close to its limit.")
    elif "cache_corrupt" in by_id:
        sig = by_id["cache_corrupt"]
        reasons_line = f"{sig['description']} (seen in `{sig['seen_in']}` logs, x{sig['count']})."
        pick(sig["service"], "data_corruption", 0.8, reasons_line)
    elif "config_error" in by_id:
        pick(service, "config", 0.6, by_id["config_error"]["description"] + ".")
    elif "traceback" in by_id and alert_name in (
        "HighErrorRate",
        "HighLatency",
        "LogErrorBurst",
    ):
        why = "Unhandled exceptions in the service logs."
        if hot_err:
            why += f" Failing route: `{hot_err['path']}` ({hot_err['value']:.2g} errors/s)."
        pick(service, "code_bug", 0.7 if hot_err else 0.6, why)
    elif alert_name == "HighLatency" and not resource_pressure:
        why = "Requests are slow while CPU, memory and datastores are healthy: a slow code path."
        if hot_slow:
            why += f" Slowest route: `{hot_slow['path']}` (p95 {hot_slow['value']:.2g} s)."
        pick(service, "code_bug", 0.7 if hot_slow else 0.5, why)
    elif rule and rule[1] == "crash":
        state = _state_of(changes, service)
        why = f"{alert_name}: {service} is down"
        if state.get("exit_code") not in (None, 0):
            why += f" (exit code {state['exit_code']})"
        pick(service, "crash", 0.75, why + ".")
    elif _state_of(changes, service).get("state") not in (None, "running"):
        pick(service, "crash", 0.7, f"{service} container is not running.")
    elif "traceback" in by_id:
        pick(service, "code_bug", 0.5, "Unhandled exceptions in the service logs.")
    elif anomalies:
        a = anomalies[0]
        pick(a.get("service") or service, "resource_exhaustion", 0.45, f"{a['name']} is abnormal.")
    else:
        pick(service, "unknown", 0.3, "No conclusive signal in logs, metrics or changes.")

    # Knowledge: a strongly matching past postmortem with the same category adds confidence.
    matches = knowledge.get("matches") or []
    top = matches[0] if matches else None
    if top and top.get("score", 0) >= 0.35 and top.get("category") == category:
        confidence = min(0.95, confidence + 0.05)
        reasons.append(f'Matches past incident "{top["title"]}" (score {top["score"]:.2f}).')

    target = affected[0] if affected else service
    svc_type = profile.services[target].type if profile and target in profile.services else None
    root_cause = _ROOT_CAUSE_TEXT.get((svc_type or "", category))
    if root_cause is None:
        root_cause = {
            "dependency_down": f"{target} is down or unreachable, breaking its dependents.",
            "crash": f"{target} crashed / stopped and is not serving.",
            "resource_exhaustion": f"{target} exhausted a resource (memory/connections).",
            "bad_deploy": f"A recent deploy of {target} introduced a regression.",
            "config": f"{target} has a configuration error.",
            "code_bug": (
                f"A slow code path in {target} makes requests slow; it needs a code change."
                if alert_name == "HighLatency"
                else f"A code bug in {target} raises unhandled exceptions."
            ),
            "data_corruption": (
                f"A corrupted entry in {target} is served to the application, which cannot "
                "decode it, so requests fail."
            ),
            "network": f"Network connectivity to {target} is failing.",
            "unknown": f"Root cause of {alert_name} on {target or 'the service'} is unclear.",
        }[category]
    evidence_lines = [f"- {s['description']} (seen in `{s['seen_in']}` logs)" for s in signals[:4]]
    evidence_lines += [f"- {a['name']} = {a['value']:.3g}" for a in anomalies[:3]]
    explanation = "\n".join(
        [*reasons, *(["", "**Signals**", *evidence_lines] if evidence_lines else [])]
    )
    return {
        "root_cause": root_cause,
        "explanation": explanation,
        "confidence": round(confidence, 2),
        "category": category,
        "affected_services": affected or ([service] if service else []),
    }


# --------------------------------------------------------------------------------------
# Offline remediation plan
# --------------------------------------------------------------------------------------


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def corrupt_key_patterns(signals: list[dict[str, Any]], snap: dict[str, Any]) -> list[str]:
    """Narrow a cache flush to the key prefixes named in the failing code line.

    `products = json.loads(cached)` + Redis prefixes [`products:`, `views:`] -> [`products:*`].
    """
    words: set[str] = set()
    for s in signals:
        if s.get("id") == "cache_corrupt":
            words |= {w.lower() for w in _IDENT.findall(s.get("line") or "")}
    out = []
    for item in snap.get("top_prefixes") or []:
        prefix = str(item.get("prefix") or "")
        head = prefix.split(":", 1)[0].lower()
        if prefix.endswith(":") and head and head in words:
            out.append(prefix + "*")
    return out


def candidate_actions(
    *,
    rca: dict[str, Any],
    service: str | None,
    profile: ProjectProfile,
    changes: dict[str, Any],
    datastores: dict[str, Any] | None = None,
    logs_signals: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Ordered list of {action, target, params, reason} for the RCA (not yet allowlisted)."""
    category = rca.get("category", "unknown")
    affected = [s for s in rca.get("affected_services") or [] if s in profile.services]
    if not affected and service in profile.services:
        affected = [service]  # type: ignore[list-item]
    out: list[dict[str, Any]] = []

    def add(action: str, target: str, reason: str, **params: Any) -> None:
        out.append({"action": action, "target": target, "params": params, "reason": reason})

    if category == "code_bug":
        # Restarting cannot fix code: a pull request (when possible) or a human must.
        return []
    for target in affected:
        svc_type = profile.services[target].type
        state = _state_of(changes, target).get("state")
        down = state is not None and state not in ("running", "restarting")
        snap = (datastores or {}).get(target) or {}
        if category == "resource_exhaustion" and svc_type == "redis":
            pattern = snap.get("dominant_pattern")
            if pattern:
                add(
                    "flush_redis_keys",
                    target,
                    f"Delete the `{pattern}` keys that fill Redis memory.",
                    pattern=pattern,
                )
            add(
                "flush_redis_keys",
                target,
                "Free Redis memory so writes succeed again.",
                pattern="*",
            )
            add("restart_container", target, "Restart Redis if flushing does not recover it.")
        elif category == "data_corruption" and svc_type == "redis":
            for pattern in corrupt_key_patterns(logs_signals or [], snap):
                add(
                    "flush_redis_keys",
                    target,
                    f"Delete the corrupted `{pattern}` cache entries; they are rebuilt on read.",
                    pattern=pattern,
                )
            add("flush_redis_keys", target, "Drop the whole cache (rebuilt on read).", pattern="*")
        elif category == "resource_exhaustion" and svc_type == "postgres":
            add(
                "kill_idle_pg_connections",
                target,
                "Release connection slots held by idle sessions.",
                idle_seconds=snap.get("suggested_idle_seconds", 60),
            )
            add("restart_container", target, "Restart Postgres to drop all connections.")
        elif category == "resource_exhaustion" and svc_type == "mysql":
            add(
                "kill_idle_mysql_connections",
                target,
                "Release connection slots held by idle sessions.",
                idle_seconds=snap.get("suggested_idle_seconds", 60),
            )
            add("restart_container", target, "Restart MySQL to drop all connections.")
        elif category == "resource_exhaustion" and svc_type == "mongo":
            if snap.get("slow_count"):
                add(
                    "kill_slow_mongo_operations",
                    target,
                    f"Kill the {snap['slow_count']} operation(s) that run for a long time.",
                    seconds=snap.get("suggested_slow_seconds", 30),
                )
            add("restart_container", target, "Restart MongoDB to drop all connections.")
        elif category == "bad_deploy" and changes.get("previous_image"):
            add(
                "rollback_image",
                target,
                f"Roll back to the previous image {changes['previous_image']}.",
                image=changes["previous_image"],
            )
            add("restart_container", target, "Restart as a fallback mitigation.")
        elif down:
            add("start_container", target, f"{target} is {state}; start it.")
            add("restart_container", target, f"Restart {target} if starting is not enough.")
        else:
            add("restart_container", target, f"Restart {target} to recover it.")
    if not out and service in profile.services:
        add("restart_container", service, f"Restart {service} as a generic mitigation.")  # type: ignore[arg-type]
    return out


def allowlisted(
    candidates: list[dict[str, Any]], profile: ProjectProfile, limit: int = 3
) -> list[dict[str, Any]]:
    """Keep only actions the profile allows on the target (deduplicated, in order)."""
    seen: set[tuple[str, str, str]] = set()
    out = []
    for c in candidates:
        key = (c["action"], c["target"], json.dumps(c.get("params") or {}, sort_keys=True))
        if key in seen or profile.rule_for(c["action"], c["target"]) is None:
            continue
        seen.add(key)
        out.append(c)
    return out[:limit]
