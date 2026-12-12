/**
 * Realistic agent output for each chaos scenario. Used by the in-browser mock to simulate
 * incidents progressing through the agent graph, and to back-fill historical incidents.
 */
import type { AgentName, Evidence, RCA, RemediationAction, Severity } from "../types";

export interface StepTemplate {
  title: string;
  summary: string;
  evidence: Evidence[];
  tokens?: number;
}

export interface ScenarioTemplate {
  name: string;
  title: string;
  description: string;
  project: string;
  expected_alerts: string[];
  expected_fix: string;
  incident: {
    title: string;
    alert_name: string;
    service: string;
    severity: Severity;
    summary: string;
    description: string;
  };
  /** Effect on the affected service while the incident is open. */
  effect: { state?: "running" | "restarting" | "exited"; health: "healthy" | "unhealthy" | "starting"; cpu?: number; memRatio?: number };
  steps: (t0: number) => Record<AgentName, StepTemplate>;
  rca: Omit<RCA, "evidence_refs">;
  actions: Pick<RemediationAction, "action" | "target" | "params" | "reason" | "risk" | "dry_run" | "result">[];
  postmortem: { symptoms: string; root_cause: string; resolution: string; tags: string[] };
}

const ts = (t: number) => new Date(t).toISOString().replace("Z", "").slice(0, 23) + "Z";

function logs(t0: number, lines: [offsetSec: number, level: string, msg: string][]) {
  return lines.map(([o, l, m]) => `${ts(t0 + o * 1000)} ${l.padEnd(5)} ${m}`).join("\n");
}

export function series(t0: number, fn: (i: number, n: number) => number, n = 30, stepSec = 20) {
  const start = t0 - (n - 6) * stepSec * 1000;
  return Array.from({ length: n }, (_, i) => ({
    t: new Date(start + i * stepSec * 1000).toISOString(),
    v: Math.round(fn(i, n) * 100) / 100,
  }));
}

const noise = (i: number, amp: number) => Math.sin(i * 1.7) * amp * 0.5 + Math.cos(i * 0.9) * amp * 0.5;
const spike = (base: number, peak: number, at: number) => (i: number) => (i < at ? base + noise(i, base * 0.06) : peak + noise(i, peak * 0.03));
const ramp = (from: number, to: number, startAt: number, endAt: number) => (i: number) =>
  i < startAt ? from + noise(i, from * 0.04) : i > endAt ? to + noise(i, to * 0.01) : from + ((to - from) * (i - startAt)) / (endAt - startAt);

const common = {
  verifier: (svc: string, check: string): StepTemplate => ({
    title: `Verifying ${svc} recovery`,
    summary: `${check}\n\nAll checks green for **3 consecutive probes** (30 s). Incident can be closed.`,
    evidence: [
      { kind: "health", title: "Health probe", content: "200 OK · 41 ms\n200 OK · 38 ms\n200 OK · 36 ms", source: `http://demo-target-${svc}:8000/health` },
    ],
  }),
};

export const SCENARIOS: ScenarioTemplate[] = [
  {
    name: "redis-oom",
    title: "Redis out of memory",
    description: "Fills redis to maxmemory so writes fail with OOM errors and the cart API starts returning 500s.",
    project: "demo-target",
    expected_alerts: ["RedisMemoryHigh", "HighErrorRate"],
    expected_fix: "flush_redis_keys",
    incident: {
      title: "Redis memory at 99% — writes failing with OOM",
      alert_name: "RedisMemoryHigh",
      service: "redis",
      severity: "critical",
      summary: "redis used_memory is 99.2% of maxmemory (64 MiB) for 2m",
      description: "Prometheus alert RedisMemoryHigh fired for demo-target/redis. HighErrorRate fired 40 s later for demo-target/api.",
    },
    effect: { health: "unhealthy", cpu: 38, memRatio: 0.99 },
    steps: (t0) => ({
      triage: {
        title: "Triaging RedisMemoryHigh on demo-target/redis",
        summary:
          "Grouped **2 alerts** (`RedisMemoryHigh`, `HighErrorRate`) into one incident. Severity **critical**: `api` is marked critical and depends on `redis`.",
        evidence: [{ kind: "event", title: "Alert group", content: "RedisMemoryHigh  firing  redis  (2m)\nHighErrorRate    firing  api    (40s)", source: "alertmanager" }],
        tokens: 812,
      },
      logs: {
        title: "Scanning demo-target-api and demo-target-redis logs",
        summary: "Found **1,284** `OOM command not allowed` errors in `api` over the last 3 minutes, all on `SET cart:*` and `SETEX cache:*`. Redis logs show maxmemory reached.",
        evidence: [
          {
            kind: "log",
            title: "demo-target-api — error cluster (1,284×)",
            source: "demo-target-api",
            content: logs(t0, [
              [-62, "INFO", 'GET /products 200 12ms'],
              [-41, "ERROR", "redis.exceptions.ResponseError: OOM command not allowed when used memory > 'maxmemory'."],
              [-41, "ERROR", '  File "/app/app/cache.py", line 58, in set_cached'],
              [-40, "ERROR", "POST /cart/items 500 3ms"],
              [-38, "ERROR", "redis.exceptions.ResponseError: OOM command not allowed when used memory > 'maxmemory'."],
              [-37, "WARN", "cache write failed for key=cache:product:4821, serving uncached"],
              [-35, "ERROR", "POST /cart/items 500 2ms"],
            ]),
          },
          {
            kind: "log",
            title: "demo-target-redis",
            source: "demo-target-redis",
            content: logs(t0, [
              [-130, "WARN", "1:M  WARNING: maxmemory 64mb reached, policy noeviction"],
              [-95, "INFO", "1:M  DB saved on disk"],
              [-60, "WARN", "1:M  WARNING: maxmemory 64mb reached, policy noeviction"],
            ]),
          },
        ],
        tokens: 3120,
      },
      metrics: {
        title: "Querying Prometheus for redis and api",
        summary: "`redis_memory_used_bytes` climbed from **38 MiB → 63.5 MiB** in 4 minutes and flat-lined at maxmemory. API 5xx rate jumped to **31%** at the same moment.",
        evidence: [
          {
            kind: "metric",
            title: "redis memory used (MiB)",
            source: 'redis_memory_used_bytes{project="demo-target"} / 2^20',
            content: "Peaked at 63.5 MiB of 64 MiB",
            data: series(t0, ramp(38, 63.5, 12, 22)),
          },
          {
            kind: "metric",
            title: "api 5xx ratio (%)",
            source: 'sum(rate(http_requests_total{service="api",status=~"5.."}[1m])) / sum(rate(http_requests_total{service="api"}[1m]))',
            content: "0.2% → 31%",
            data: series(t0, spike(0.3, 31, 23)),
          },
        ],
        tokens: 1890,
      },
      changes: {
        title: "Checking recent deploys and config changes",
        summary: "No image changes in 24 h. Redis runs with `maxmemory 64mb` and `maxmemory-policy noeviction`, so it refuses writes instead of evicting.",
        evidence: [
          { kind: "change", title: "Container config", source: "docker inspect demo-target-redis", content: "Cmd: redis-server --maxmemory 64mb --maxmemory-policy noeviction\nImage: redis:7.4-alpine (unchanged 6d)" },
        ],
        tokens: 940,
      },
      knowledge: {
        title: "Searching past postmortems",
        summary: "Strong match (**0.91**) with *Redis OOM from unbounded cache keys* — resolved by flushing `cache:*` keys, sessions kept intact.",
        evidence: [{ kind: "postmortem", title: "Redis OOM from unbounded cache keys", content: "Resolution: FLUSH keys matching cache:* (non-critical), then add TTLs.", source: "qdrant · score 0.91" }],
        tokens: 610,
      },
      rca: {
        title: "Correlating evidence into a root cause",
        summary: "Redis reached its 64 MiB limit with a `noeviction` policy; cache keys without TTL filled memory and every write from `api` now fails.",
        evidence: [],
        tokens: 4210,
      },
      planner: {
        title: "Planning remediation",
        summary: "Proposed **1 action** from the project allowlist: flush the non-critical `cache:*` keyspace (≈52 MiB). Session and cart keys are preserved.",
        evidence: [],
        tokens: 1505,
      },
      policy: { title: "Applying remediation policy", summary: "", evidence: [] },
      executor: {
        title: "Executing flush_redis_keys on redis",
        summary: "Deleted **48,213** keys matching `cache:*` in 1.2 s. Memory dropped to 11.4 MiB.",
        evidence: [{ kind: "event", title: "Docker exec", source: "demo-target-redis", content: "redis-cli --scan --pattern 'cache:*' | xargs redis-cli UNLINK\n(integer) 48213" }],
      },
      verifier: common.verifier("api", "Redis memory at **18%** of maxmemory. API 5xx ratio back to **0.1%**. `POST /cart/items` returning 201."),
      postmortem: { title: "Writing postmortem", summary: "Postmortem saved to the knowledge base and embedded for future matching.", evidence: [], tokens: 2240 },
    }),
    rca: {
      root_cause: "Redis hit its 64 MiB maxmemory with a noeviction policy, so every write from demo-target-api fails with OOM errors.",
      explanation:
        "- `cache:*` keys are written **without a TTL** by `app/cache.py:58`, so memory grows unbounded.\n- Redis is configured with `maxmemory-policy noeviction`, which rejects writes instead of evicting.\n- At 03:41 memory reached the limit; from that moment `SET`/`SETEX` calls fail and the cart endpoints return 500.\n- No deploy or config change preceded the incident — this is gradual exhaustion, matching a past postmortem.",
      confidence: 0.93,
      category: "resource_exhaustion",
      affected_services: ["redis", "api"],
    },
    actions: [
      {
        action: "flush_redis_keys",
        target: "redis",
        params: { pattern: "cache:*" },
        reason: "Frees ~52 MiB immediately; cache keys are safe to drop (rebuilt on read).",
        risk: "medium",
        dry_run: "Will UNLINK ~48,200 keys matching `cache:*` (≈52 MiB) on demo-target-redis. Keys matching `session:*` and `cart:*` are untouched. Expect a brief cache-miss spike on /products.",
        result: "Deleted 48,213 keys. used_memory 63.5 MiB → 11.4 MiB.",
      },
    ],
    postmortem: {
      symptoms: "Cart writes failing with 500; RedisMemoryHigh and HighErrorRate firing.",
      root_cause: "cache:* keys written without TTL filled Redis to maxmemory under a noeviction policy.",
      resolution: "Flushed cache:* keys (48k). Follow-up: add TTL in app/cache.py and switch policy to allkeys-lru.",
      tags: ["redis", "oom", "cache", "ttl"],
    },
  },
  {
    name: "backend-crashloop",
    title: "Backend crash loop",
    description: "Leaks memory in the API until the container is OOM-killed and restarts repeatedly.",
    project: "demo-target",
    expected_alerts: ["ContainerRestarting", "ApiDown"],
    expected_fix: "restart_container",
    incident: {
      title: "demo-target-api restarting repeatedly (OOMKilled)",
      alert_name: "ContainerRestarting",
      service: "api",
      severity: "critical",
      summary: "demo-target-api restarted 4 times in 5 minutes",
      description: "Docker events: die (exit 137, OOMKilled) ×4 for demo-target-api.",
    },
    effect: { state: "restarting", health: "unhealthy", cpu: 92, memRatio: 0.98 },
    steps: (t0) => ({
      triage: {
        title: "Triaging ContainerRestarting on demo-target/api",
        summary: "Docker reported `die` with **exit code 137 (OOMKilled)** four times. `api` is critical → severity **critical**.",
        evidence: [{ kind: "event", title: "Docker events", source: "docker events", content: "die   demo-target-api  exitCode=137 oomKilled=true\ndie   demo-target-api  exitCode=137 oomKilled=true\nstart demo-target-api\ndie   demo-target-api  exitCode=137 oomKilled=true" }],
        tokens: 760,
      },
      logs: {
        title: "Scanning demo-target-api logs",
        summary: "Memory warnings from the image thumbnail cache before each crash; no application exceptions.",
        evidence: [
          {
            kind: "log",
            title: "demo-target-api (last 60 lines before kill)",
            source: "demo-target-api",
            content: logs(t0, [
              [-48, "INFO", "GET /products?page=12 200 88ms"],
              [-31, "WARN", "thumbnail cache size=1912 entries (~410 MiB)"],
              [-22, "WARN", "gc: collected 0 objects, rss=498MiB"],
              [-9, "WARN", "thumbnail cache size=2304 entries (~495 MiB)"],
              [-2, "INFO", "Killed"],
              [0, "INFO", "Started server process [1]"],
            ]),
          },
        ],
        tokens: 2840,
      },
      metrics: {
        title: "Querying container memory & restarts",
        summary: "Memory climbs linearly to the **512 MiB** limit in ~90 s after each start, then the kernel kills the process.",
        evidence: [
          {
            kind: "metric",
            title: "api memory (MiB)",
            source: 'container_memory_working_set_bytes{name="demo-target-api"} / 2^20',
            content: "Saw-tooth up to the 512 MiB limit",
            data: series(t0, (i) => 140 + ((i * 47) % 380) + noise(i, 8)),
          },
          {
            kind: "metric",
            title: "restarts (5m)",
            source: 'changes(container_start_time_seconds{name="demo-target-api"}[5m])',
            content: "4 restarts",
            data: series(t0, (i) => Math.min(4, Math.max(0, Math.floor((i - 14) / 3)))),
          },
        ],
        tokens: 1710,
      },
      changes: {
        title: "Checking recent deploys",
        summary: "No image change. Feature flag `THUMBNAIL_CACHE=unbounded` was enabled 2 h ago via environment.",
        evidence: [{ kind: "change", title: "Env diff", source: "docker inspect demo-target-api", content: "+ THUMBNAIL_CACHE=unbounded\n  IMAGE demo-target-api:1.4.0 (unchanged)" }],
        tokens: 820,
      },
      knowledge: {
        title: "Searching past postmortems",
        summary: "Partial match (**0.74**) with *API memory leak after cache flag* — mitigated by restart, fixed by bounding cache.",
        evidence: [{ kind: "postmortem", title: "API memory leak after cache flag", content: "Restart restored service; LRU bound added in follow-up PR.", source: "qdrant · score 0.74" }],
        tokens: 590,
      },
      rca: { title: "Correlating evidence into a root cause", summary: "Unbounded in-process thumbnail cache exhausts the 512 MiB container limit, causing OOM kills.", evidence: [], tokens: 3980 },
      planner: { title: "Planning remediation", summary: "Proposed **1 low-risk action**: restart `api` with a clean heap. Follow-up: bound the cache.", evidence: [], tokens: 1220 },
      policy: { title: "Applying remediation policy", summary: "", evidence: [] },
      executor: {
        title: "Executing restart_container on api",
        summary: "Container restarted in **3.1 s**; health endpoint responding.",
        evidence: [{ kind: "event", title: "Docker API", source: "POST /containers/demo-target-api/restart", content: "204 No Content (3.1s)" }],
      },
      verifier: common.verifier("api", "Container `running` and `healthy`. Memory stable at **162 MiB** for 30 s, no new `die` events."),
      postmortem: { title: "Writing postmortem", summary: "Postmortem saved to the knowledge base.", evidence: [], tokens: 2010 },
    }),
    rca: {
      root_cause: "An unbounded in-process thumbnail cache (THUMBNAIL_CACHE=unbounded) grows past the 512 MiB limit and the api container is OOM-killed in a loop.",
      explanation:
        "- Each restart shows the same linear memory growth (~4 MiB/s) under normal traffic.\n- Logs show the cache reaching ~500 MiB right before every kill; no exceptions.\n- The flag was enabled 2 h before the first crash.\n- A restart buys time; the durable fix is an LRU bound.",
      confidence: 0.86,
      category: "resource_exhaustion",
      affected_services: ["api"],
    },
    actions: [
      {
        action: "restart_container",
        target: "api",
        params: {},
        reason: "Clears the leaked heap and restores service immediately.",
        risk: "low",
        dry_run: "Will `docker restart demo-target-api` (timeout 10 s). Expected downtime ≈3 s; in-flight requests are retried by nginx.",
        result: "Restarted in 3.1 s. Health check passing.",
      },
    ],
    postmortem: {
      symptoms: "api container OOMKilled 4× in 5 minutes; 502s from web.",
      root_cause: "Unbounded thumbnail cache enabled by feature flag.",
      resolution: "Restarted api; follow-up to cap the cache at 128 MiB.",
      tags: ["api", "oom", "memory-leak", "restart"],
    },
  },
  {
    name: "pg-conn-exhaust",
    title: "Postgres connection exhaustion",
    description: "Opens idle connections until Postgres hits max_connections and the API can't get a connection.",
    project: "demo-target",
    expected_alerts: ["PostgresTooManyConnections"],
    expected_fix: "kill_idle_pg_connections",
    incident: {
      title: "Postgres at max_connections (100/100)",
      alert_name: "PostgresTooManyConnections",
      service: "postgres",
      severity: "warning",
      summary: "pg_stat_activity count is 100 of max_connections 100",
      description: "Prometheus alert PostgresTooManyConnections fired for demo-target/postgres.",
    },
    effect: { health: "healthy", cpu: 24, memRatio: 0.62 },
    steps: (t0) => ({
      triage: { title: "Triaging PostgresTooManyConnections", summary: "Single alert, severity **warning** — reads still succeed but new connections are refused.", evidence: [], tokens: 640 },
      logs: {
        title: "Scanning demo-target-postgres and api logs",
        summary: "`FATAL: sorry, too many clients already` ×212 in postgres; api pool timeouts.",
        evidence: [
          {
            kind: "log",
            title: "demo-target-postgres",
            source: "demo-target-postgres",
            content: logs(t0, [
              [-30, "FATAL", "sorry, too many clients already"],
              [-28, "FATAL", "sorry, too many clients already"],
              [-21, "FATAL", "remaining connection slots are reserved for non-replication superuser connections"],
            ]),
          },
          {
            kind: "log",
            title: "demo-target-api",
            source: "demo-target-api",
            content: logs(t0, [[-27, "ERROR", "sqlalchemy.exc.TimeoutError: QueuePool limit of size 20 overflow 10 reached, connection timed out, timeout 30.00"]]),
          },
        ],
        tokens: 2210,
      },
      metrics: {
        title: "Querying pg_stat_activity",
        summary: "**87 of 100** connections are `idle` for more than 5 minutes, all from client `chaos-load`.",
        evidence: [
          { kind: "metric", title: "connections", source: 'pg_stat_activity_count{datname="shop"}', content: "100 / 100", data: series(t0, ramp(18, 100, 10, 20)) },
          { kind: "metric", title: "idle connections", source: 'pg_stat_activity_count{state="idle"}', content: "87 idle", data: series(t0, ramp(6, 87, 10, 20)) },
        ],
        tokens: 1540,
      },
      changes: { title: "Checking recent deploys", summary: "No deploys. A new client `chaos-load` connected 6 minutes ago.", evidence: [], tokens: 520 },
      knowledge: {
        title: "Searching past postmortems",
        summary: "Match (**0.88**) with *Connection leak from batch job* — resolved by terminating idle sessions.",
        evidence: [{ kind: "postmortem", title: "Connection leak from batch job", content: "pg_terminate_backend on idle > 60s", source: "qdrant · score 0.88" }],
        tokens: 480,
      },
      rca: { title: "Correlating evidence into a root cause", summary: "A client leaked 87 idle connections, exhausting max_connections.", evidence: [], tokens: 3550 },
      planner: { title: "Planning remediation", summary: "Proposed **1 low-risk action**: terminate connections idle for > 60 s.", evidence: [], tokens: 990 },
      policy: { title: "Applying remediation policy", summary: "", evidence: [] },
      executor: {
        title: "Executing kill_idle_pg_connections on postgres",
        summary: "Terminated **87** idle backends.",
        evidence: [{ kind: "event", title: "SQL", source: "demo-target-postgres", content: "SELECT pg_terminate_backend(pid) FROM pg_stat_activity\n WHERE state = 'idle' AND state_change < now() - interval '60 seconds';\n-- 87 rows" }],
      },
      verifier: common.verifier("api", "Connections at **14/100**. API pool healthy, p95 latency 48 ms."),
      postmortem: { title: "Writing postmortem", summary: "Postmortem saved.", evidence: [], tokens: 1800 },
    }),
    rca: {
      root_cause: "Client `chaos-load` leaked 87 idle connections, exhausting Postgres max_connections so the API pool can't connect.",
      explanation: "- 87/100 sessions idle > 5 min, all from one client.\n- API errors are pool timeouts, not query failures.\n- No config change on Postgres.",
      confidence: 0.9,
      category: "resource_exhaustion",
      affected_services: ["postgres", "api"],
    },
    actions: [
      {
        action: "kill_idle_pg_connections",
        target: "postgres",
        params: { idle_seconds: 60 },
        reason: "Frees connection slots without touching active transactions.",
        risk: "low",
        dry_run: "Will run `pg_terminate_backend` on ~87 sessions in state `idle` for > 60 s. Active and `idle in transaction` sessions are skipped.",
        result: "Terminated 87 idle sessions. 14/100 connections in use.",
      },
    ],
    postmortem: {
      symptoms: "PostgresTooManyConnections; API pool timeouts.",
      root_cause: "Leaked idle connections from a batch client.",
      resolution: "Killed idle connections; set idle_session_timeout=5min.",
      tags: ["postgres", "connections", "pool"],
    },
  },
  {
    name: "bad-deploy",
    title: "Bad deploy",
    description: "Recreates the API with a broken image tag so requests fail; the fix is to roll back.",
    project: "demo-target",
    expected_alerts: ["HighErrorRate"],
    expected_fix: "rollback_image",
    incident: {
      title: "API error rate 64% after deploy of 1.4.1",
      alert_name: "HighErrorRate",
      service: "api",
      severity: "critical",
      summary: "api 5xx ratio 64% for 1m",
      description: "HighErrorRate fired 70 s after demo-target-api was recreated with image 1.4.1.",
    },
    effect: { health: "unhealthy", cpu: 12, memRatio: 0.3 },
    steps: (t0) => ({
      triage: { title: "Triaging HighErrorRate on demo-target/api", summary: "Severity **critical**: user-facing error rate above 50%.", evidence: [], tokens: 700 },
      logs: {
        title: "Scanning demo-target-api logs",
        summary: "Every request fails with `ImportError: cannot import name 'PriceRule'` — present only since container start.",
        evidence: [
          {
            kind: "log",
            title: "demo-target-api",
            source: "demo-target-api",
            content: logs(t0, [
              [-70, "INFO", "Started server process [1] (demo-target-api:1.4.1)"],
              [-66, "ERROR", "ImportError: cannot import name 'PriceRule' from 'app.pricing' (/app/app/pricing.py)"],
              [-66, "ERROR", "GET /products 500 4ms"],
              [-61, "ERROR", "GET /products 500 3ms"],
            ]),
          },
        ],
        tokens: 2400,
      },
      metrics: {
        title: "Querying api error rate",
        summary: "5xx ratio jumped from **0.2% → 64%** exactly at the container start time.",
        evidence: [{ kind: "metric", title: "api 5xx ratio (%)", source: 'sum(rate(http_requests_total{service="api",status=~"5.."}[1m]))', content: "64%", data: series(t0, spike(0.2, 64, 22)) }],
        tokens: 1300,
      },
      changes: {
        title: "Checking recent deploys",
        summary: "Image changed **1.4.0 → 1.4.1** 72 s before the alert. Commit `a91f3c2` renamed `PriceRule`.",
        evidence: [{ kind: "change", title: "Image change", source: "docker events", content: "demo-target-api  demo-target-api:1.4.0 → demo-target-api:1.4.1\ncommit a91f3c2  refactor(pricing): rename PriceRule → PricingRule" }],
        tokens: 1150,
      },
      knowledge: { title: "Searching past postmortems", summary: "Match (**0.81**) with *Broken release rolled back*.", evidence: [], tokens: 450 },
      rca: { title: "Correlating evidence into a root cause", summary: "Release 1.4.1 ships an import of a renamed symbol; every request fails.", evidence: [], tokens: 3700 },
      planner: { title: "Planning remediation", summary: "Proposed **rollback** to `demo-target-api:1.4.0` (high risk → needs approval).", evidence: [], tokens: 1100 },
      policy: { title: "Applying remediation policy", summary: "", evidence: [] },
      executor: {
        title: "Executing rollback_image on api",
        summary: "Recreated `api` from `demo-target-api:1.4.0` in **6.4 s**.",
        evidence: [{ kind: "event", title: "Docker API", source: "demo-target-api", content: "pull demo-target-api:1.4.0 (cached)\nrecreate demo-target-api  ok (6.4s)" }],
      },
      verifier: common.verifier("api", "5xx ratio **0.1%**, `/products` returning 200."),
      postmortem: { title: "Writing postmortem", summary: "Postmortem saved.", evidence: [], tokens: 1900 },
    }),
    rca: {
      root_cause: "Release demo-target-api:1.4.1 imports a renamed symbol (PriceRule), so every request raises ImportError.",
      explanation: "- Errors start exactly at the new container's start time.\n- Commit `a91f3c2` renamed the class without updating `app/routes/products.py`.\n- Previous tag 1.4.0 was healthy for 6 days.",
      confidence: 0.95,
      category: "bad_deploy",
      affected_services: ["api"],
    },
    actions: [
      {
        action: "rollback_image",
        target: "api",
        params: { image: "demo-target-api:1.4.0" },
        reason: "Previous image was healthy for 6 days.",
        risk: "high",
        dry_run: "Will recreate demo-target-api from image `demo-target-api:1.4.0` (currently 1.4.1). Env and volumes unchanged. ~6 s downtime.",
        result: "Rolled back to 1.4.0. Health check passing.",
      },
    ],
    postmortem: {
      symptoms: "64% 5xx right after a deploy.",
      root_cause: "Renamed symbol not updated in importing module.",
      resolution: "Rolled back to 1.4.0; CI import check added.",
      tags: ["deploy", "rollback", "api"],
    },
  },
  {
    name: "code-bug",
    title: "Code bug in /products",
    description: "Enables a code path with a division-by-zero bug; AutoOps rolls back and opens a GitHub PR with the fix.",
    project: "demo-target",
    expected_alerts: ["HighErrorRate"],
    expected_fix: "open_pull_request",
    incident: {
      title: "ZeroDivisionError in /products discount calculation",
      alert_name: "HighErrorRate",
      service: "api",
      severity: "warning",
      summary: "api 5xx ratio 12% on GET /products",
      description: "HighErrorRate fired for demo-target/api; errors limited to products with 0 quantity tiers.",
    },
    effect: { health: "healthy", cpu: 21, memRatio: 0.34 },
    steps: (t0) => ({
      triage: { title: "Triaging HighErrorRate on demo-target/api", summary: "Severity **warning**: 12% of `/products` requests fail.", evidence: [], tokens: 690 },
      logs: {
        title: "Scanning demo-target-api logs",
        summary: "One stack trace: `ZeroDivisionError` in `app/pricing.py:42` (`bulk_discount`).",
        evidence: [
          {
            kind: "log",
            title: "demo-target-api — stack trace",
            source: "demo-target-api",
            content: logs(t0, [
              [-20, "ERROR", "Traceback (most recent call last):"],
              [-20, "ERROR", '  File "/app/app/routes/products.py", line 31, in list_products'],
              [-20, "ERROR", '  File "/app/app/pricing.py", line 42, in bulk_discount'],
              [-20, "ERROR", "    return price * (1 - tier.discount / tier.min_qty)"],
              [-20, "ERROR", "ZeroDivisionError: division by zero"],
            ]),
          },
        ],
        tokens: 2600,
      },
      metrics: { title: "Querying api error rate", summary: "Steady **12%** 5xx since the `bulk_pricing` flag was enabled.", evidence: [{ kind: "metric", title: "api 5xx ratio (%)", source: "http_requests_total", content: "12%", data: series(t0, spike(0.2, 12, 20)) }], tokens: 1200 },
      changes: { title: "Checking recent changes", summary: "Feature flag `BULK_PRICING=1` enabled; code path added in commit `5c0e9d1`.", evidence: [{ kind: "change", title: "git log app/pricing.py", source: "github", content: "5c0e9d1 feat(pricing): bulk tiers (3 days ago)" }], tokens: 1400 },
      knowledge: { title: "Searching past postmortems", summary: "No close match (best 0.42). Treating as new bug.", evidence: [], tokens: 400 },
      rca: { title: "Correlating evidence into a root cause", summary: "`bulk_discount` divides by `tier.min_qty`, which is 0 for the default tier.", evidence: [], tokens: 5100 },
      planner: { title: "Planning remediation", summary: "Proposed **2 actions**: disable code path via rollback (mitigation) and open a PR with the fix.", evidence: [], tokens: 2600 },
      policy: { title: "Applying remediation policy", summary: "", evidence: [] },
      executor: {
        title: "Executing remediation",
        summary: "Opened PR **#42** `fix(pricing): guard zero min_qty tier` with a regression test.",
        evidence: [{ kind: "change", title: "Diff", source: "app/pricing.py", content: "-    return price * (1 - tier.discount / tier.min_qty)\n+    if tier.min_qty <= 0:\n+        return price\n+    return price * (1 - tier.discount / tier.min_qty)" }],
      },
      verifier: common.verifier("api", "5xx ratio **0.1%** after mitigation. PR awaiting human review."),
      postmortem: { title: "Writing postmortem", summary: "Postmortem saved.", evidence: [], tokens: 2300 },
    }),
    rca: {
      root_cause: "bulk_discount() in app/pricing.py:42 divides by tier.min_qty, which is 0 for the default tier, raising ZeroDivisionError.",
      explanation: "- Only products with a default tier fail (12% of catalog).\n- Introduced in commit `5c0e9d1`, activated by `BULK_PRICING=1`.\n- Fix: guard `min_qty <= 0` and add a regression test.",
      confidence: 0.88,
      category: "code_bug",
      affected_services: ["api"],
    },
    actions: [
      {
        action: "open_pull_request",
        target: "api",
        params: {
          title: "fix(pricing): guard zero min_qty tier",
          body: "Root cause: the default tier has min_qty=0 and the discount divides by it.\n\nFix: skip tiers with min_qty <= 0.",
          branch: "autoops/fix-bulk-discount",
          // same shape the real backend sends: the COMPLETE new content of each changed file
          files: [
            {
              path: "app/pricing.py",
              content: Array.from({ length: 48 }, (_, i) =>
                i === 20
                  ? "        unit = total / tier.min_qty if tier.min_qty > 0 else total  # guard: default tier has min_qty=0"
                  : `    # line ${i + 1}: the rest of the module is unchanged and can contain very long lines such as ${"x".repeat(90)}`,
              ).join("\n"),
            },
          ],
        },
        reason: "Durable fix; human reviews and merges.",
        risk: "medium",
        dry_run: "Will open a PR against `main` on Vyom077/autoops from branch `autoops/fix-bulk-discount` changing 2 files (+14 −1). Nothing is merged automatically.",
        result: "Opened PR #42.",
      },
    ],
    postmortem: {
      symptoms: "12% 5xx on /products.",
      root_cause: "Division by zero for default pricing tier.",
      resolution: "PR #42 adds a guard and a test.",
      tags: ["code-bug", "pricing", "pull-request"],
    },
  },
];

export function getScenario(name: string) {
  return SCENARIOS.find((s) => s.name === name);
}
