"""Read-only Redis / Postgres / MySQL (MariaDB) / MongoDB inspection via `docker exec`.

The snapshots feed the RCA and choose remediation params: which Redis key pattern dominates
memory, and how old the idle database connections are. No credentials are handled here: the
commands run inside the database container and read the container's own environment
(`MYSQL_ROOT_PASSWORD`, `MONGO_INITDB_ROOT_*`, ...), so AutoOps never sees a password.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from autoops.tools.docker import DockerAPI

log = logging.getLogger(__name__)

KEY_SAMPLE = 5000


def key_prefix(key: str) -> str:
    """'session:bulk:12' -> 'session:bulk:', 'views:3' -> 'views:', 'plain' -> 'plain'."""
    parts = key.split(":")
    if len(parts) >= 3:
        return ":".join(parts[:2]) + ":"
    if len(parts) == 2:
        return parts[0] + ":"
    return key


def parse_info(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line and not line.startswith("#"):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


async def redis_snapshot(docker: DockerAPI, container: str) -> dict[str, Any]:
    _, info_text = await docker.exec(container, ["redis-cli", "INFO", "memory"])
    info = parse_info(info_text)
    _, keys_text = await docker.exec(
        container, ["sh", "-c", f"redis-cli --scan --count 1000 | head -n {KEY_SAMPLE}"]
    )
    keys = [k.strip() for k in keys_text.splitlines() if k.strip()]
    prefixes = Counter(key_prefix(k) for k in keys)
    used = int(info.get("used_memory", 0) or 0)
    maxmem = int(info.get("maxmemory", 0) or 0)
    top = prefixes.most_common(5)
    dominant = None
    if top and len(keys) >= 10 and top[0][1] / len(keys) >= 0.5 and top[0][0].endswith(":"):
        dominant = top[0][0] + "*"
    return {
        "used_memory": used,
        "maxmemory": maxmem,
        "ratio": round(used / maxmem, 3) if maxmem else None,
        "policy": info.get("maxmemory_policy"),
        "sampled_keys": len(keys),
        "top_prefixes": [{"prefix": p, "keys": n} for p, n in top],
        "dominant_pattern": dominant,
    }


PG_ACTIVITY_SQL = (
    "SELECT coalesce(state, '?'), coalesce(application_name, ''), count(*), "
    "coalesce(min(extract(epoch from now() - state_change))::int, 0), "
    "coalesce(max(extract(epoch from now() - state_change))::int, 0) "
    "FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND backend_type = 'client backend' "
    "GROUP BY 1, 2 ORDER BY 3 DESC"
)


async def postgres_snapshot(docker: DockerAPI, container: str) -> dict[str, Any]:
    info = await docker.container_info(container)
    env = info.env if info else {}
    user = env.get("POSTGRES_USER", "postgres")
    db = env.get("POSTGRES_DB", user)
    base = ["psql", "-U", user, "-d", db, "-tA", "-F", "|", "-c"]
    code, out = await docker.exec(container, [*base, PG_ACTIVITY_SQL])
    if code != 0:
        return {"error": out.strip()[:300]}
    groups = []
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) != 5:
            continue
        state, app, count, min_age, max_age = parts
        groups.append(
            {
                "state": state,
                "application_name": app,
                "count": int(count),
                "min_age_seconds": int(min_age),
                "max_age_seconds": int(max_age),
            }
        )
    _, max_text = await docker.exec(container, [*base, "SHOW max_connections"])
    try:
        max_connections = int(max_text.strip().splitlines()[0])
    except (ValueError, IndexError):
        max_connections = None
    total = sum(g["count"] for g in groups)
    idle = [g for g in groups if g["state"].startswith("idle")]
    return {
        "connections": total,
        "max_connections": max_connections,
        "ratio": round(total / max_connections, 3) if max_connections else None,
        "idle_connections": sum(g["count"] for g in idle),
        "groups": groups[:8],
        "suggested_idle_seconds": suggest_idle_seconds(idle),
    }


def suggest_idle_seconds(idle_groups: list[dict[str, Any]], default: int = 60) -> int:
    """Pick a threshold that catches the bulk of idle connections (5..60 s)."""
    if not idle_groups:
        return default
    biggest = max(idle_groups, key=lambda g: g["count"])
    return max(5, min(default, biggest["min_age_seconds"] - 2))


# ----------------------------------------------------------------------------------------
# MySQL / MariaDB
# ----------------------------------------------------------------------------------------

# Runs `mysql`/`mariadb` inside the container with the credentials the container itself was
# started with. $SQL is passed through the environment-free argument list below.
_MYSQL_SH = (
    "M=$(command -v mariadb || command -v mysql); "
    'U=root; P="${MYSQL_ROOT_PASSWORD:-${MARIADB_ROOT_PASSWORD:-}}"; '
    'if [ -z "$P" ] && [ -n "${MYSQL_USER:-${MARIADB_USER:-}}" ]; then '
    'U="${MYSQL_USER:-$MARIADB_USER}"; P="${MYSQL_PASSWORD:-${MARIADB_PASSWORD:-}}"; fi; '
    'MYSQL_PWD="$P" "$M" -N -B -u"$U" -e "$1"'
)


def mysql_cmd(sql: str) -> list[str]:
    """`sh -c SCRIPT sh SQL`: the SQL is an argument, never spliced into the script."""
    return ["sh", "-c", _MYSQL_SH, "sh", sql]


MYSQL_PROCESS_SQL = (
    "SELECT COMMAND, COUNT(*), MIN(TIME), MAX(TIME) FROM information_schema.PROCESSLIST "
    "WHERE ID <> CONNECTION_ID() AND USER NOT IN ('system user', 'event_scheduler') "
    "GROUP BY COMMAND ORDER BY 2 DESC"
)


def parse_mysql_groups(text: str) -> list[dict[str, Any]]:
    groups = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 4:
            continue
        command, count, min_t, max_t = parts
        try:
            groups.append(
                {
                    "state": "idle" if command == "Sleep" else command.lower(),
                    "count": int(count),
                    "min_age_seconds": int(float(min_t)),
                    "max_age_seconds": int(float(max_t)),
                }
            )
        except ValueError:
            continue
    return groups


async def mysql_snapshot(docker: DockerAPI, container: str) -> dict[str, Any]:
    code, out = await docker.exec(container, mysql_cmd(MYSQL_PROCESS_SQL))
    if code != 0:
        return {"error": out.strip()[:300]}
    groups = parse_mysql_groups(out)
    _, max_text = await docker.exec(container, mysql_cmd("SELECT @@max_connections"))
    try:
        max_connections = int(max_text.strip().splitlines()[-1])
    except (ValueError, IndexError):
        max_connections = None
    total = sum(g["count"] for g in groups)
    idle = [g for g in groups if g["state"] == "idle"]
    busy_slow = [g for g in groups if g["state"] != "idle" and g["max_age_seconds"] >= 30]
    return {
        "connections": total,
        "max_connections": max_connections,
        "ratio": round(total / max_connections, 3) if max_connections else None,
        "idle_connections": sum(g["count"] for g in idle),
        "slow_statements": sum(g["count"] for g in busy_slow),
        "groups": groups[:8],
        "suggested_idle_seconds": suggest_idle_seconds(idle),
    }


# ----------------------------------------------------------------------------------------
# MongoDB
# ----------------------------------------------------------------------------------------

_MONGO_SH = (
    "M=$(command -v mongosh || command -v mongo); "
    'if [ -n "${MONGO_INITDB_ROOT_USERNAME:-}" ]; then '
    '"$M" --quiet -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" '
    '--authenticationDatabase admin --eval "$1"; '
    'else "$M" --quiet --eval "$1"; fi'
)


def mongo_cmd(js: str) -> list[str]:
    return ["sh", "-c", _MONGO_SH, "sh", js]


MONGO_SNAPSHOT_JS = (
    "var s = db.serverStatus(); "
    "var c = s.connections || {}; "
    "var w = (s.wiredTiger && s.wiredTiger.cache) || {}; "
    "var ops = db.currentOp({active: true, secs_running: {$gt: 5}}).inprog"
    ".filter(function (o) { return o.ns && !/^(admin|local|config)\\./.test(o.ns); })"
    ".map(function (o) { "
    "return {opid: Number(o.opid), ns: o.ns, op: o.op, secs: Number(o.secs_running)}; }); "
    "print(JSON.stringify({current: Number(c.current), available: Number(c.available), "
    "cache_used: Number(w['bytes currently in the cache']), "
    "cache_max: Number(w['maximum bytes configured']), "
    "slow_ops: ops.slice(0, 10), slow_count: ops.length}))"
)


def _num(value: Any) -> int:
    """A JSON number, or 0 for anything else (mongosh may print null or an object)."""
    return int(value) if isinstance(value, int | float) and value == value else 0


async def mongo_snapshot(docker: DockerAPI, container: str) -> dict[str, Any]:
    import json

    code, out = await docker.exec(container, mongo_cmd(MONGO_SNAPSHOT_JS))
    if code != 0:
        return {"error": out.strip()[:300]}
    line = next((ln for ln in reversed(out.splitlines()) if ln.strip().startswith("{")), "")
    try:
        data = json.loads(line)
    except ValueError:
        return {"error": out.strip()[:300] or "unparsable mongosh output"}
    current = _num(data.get("current"))
    available = _num(data.get("available"))
    total = current + available
    cache_max = _num(data.get("cache_max"))
    cache_used = _num(data.get("cache_used"))
    return {
        "connections": current,
        "max_connections": total or None,
        "ratio": round(current / total, 3) if total else None,
        "cache_ratio": round(cache_used / cache_max, 3) if cache_max else None,
        "slow_operations": data.get("slow_ops") or [],
        "slow_count": int(data.get("slow_count") or 0),
        "suggested_slow_seconds": 30,
    }
