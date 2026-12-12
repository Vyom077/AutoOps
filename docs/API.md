# AutoOps API contract (v1)

This is the single source of truth shared by the backend (`autoops/`), the dashboard
(`dashboard/`) and the chaos/demo tooling (`chaos/`, `knowledge/`). Change it only together.

Base URL: `http://localhost:8000/api`. Paths below are relative to it (`GET /incidents` is
`GET /api/incidents`). `/health` and `/webhooks/*` also answer at the root. Swagger UI: `/api/docs`.
The dashboard is served from the same port; record pages are `/incidents/view?id=`,
`/deployments/view?id=`, `/knowledge/view?id=` and `/projects/view?name=` (old `/incidents/<id>`
style links redirect). All bodies are JSON. Timestamps are ISO-8601 UTC strings.
IDs are UUID strings unless noted. Errors: `{"detail": "..."}` with a 4xx/5xx status.
The bundled dashboard is same-origin. CORS matters only for another origin (`AUTOOPS_CORS_ORIGINS`,
default `http://localhost:3000`, the dashboard dev server).

## Core types

```ts
type Severity = "critical" | "warning" | "info";
type Mode = "approval" | "autonomous";
type IncidentStatus =
  | "open" | "investigating" | "awaiting_approval" | "remediating"
  | "verifying" | "resolved" | "escalated";
type StepStatus = "pending" | "running" | "completed" | "failed" | "skipped";
type ActionStatus =
  | "proposed" | "awaiting_approval" | "approved" | "rejected"
  | "executing" | "succeeded" | "failed" | "rolled_back";
type Approval = "auto" | "human";

interface Incident {
  id: string; title: string; alert_name: string;
  project: string | null; service: string | null;
  severity: Severity; status: IncidentStatus;
  source: "alertmanager" | "grafana" | "generic" | "docker_events" | "chaos" | "manual";
  summary: string; description: string;
  labels: Record<string, string>; annotations: Record<string, string>;
  alert_count: number;
  started_at: string; created_at: string; updated_at: string; resolved_at: string | null;
  mttr_seconds: number | null;          // resolved_at - started_at
  resolved_by: "autoops" | "human" | "source" | null; // who fixed it
}

interface IncidentDetail extends Incident {
  steps: AgentStep[];                   // timeline, ordered by started_at
  rca: RCA | null;
  actions: RemediationAction[];
  similar_postmortems: PostmortemMatch[];
  postmortem_id: string | null;
}

interface AgentStep {
  id: string; incident_id: string;
  agent: "triage" | "logs" | "metrics" | "changes" | "knowledge" | "rca"
       | "planner" | "policy" | "executor" | "verifier" | "postmortem";
  title: string;                         // human readable, e.g. "Scanning demo-target-api logs"
  status: StepStatus;
  started_at: string | null; finished_at: string | null;
  summary: string;                       // markdown, 1-5 lines
  evidence: Evidence[];
  model: string | null; tokens: number | null;
  run: number;                           // investigation run (1, 2, ... after re-investigate)
}

interface Evidence {
  kind: "log" | "metric" | "event" | "change" | "postmortem" | "health";
  title: string;
  content: string;                       // log excerpt / description
  data?: { t: string; v: number }[];     // metric series for sparkline
  source?: string;                       // container name, PromQL, etc.
}

interface RCA {
  root_cause: string;                    // one sentence
  explanation: string;                   // markdown
  confidence: number;                    // 0..1
  category: "crash" | "resource_exhaustion" | "dependency_down" | "bad_deploy"
          | "config" | "code_bug" | "data_corruption" | "network" | "unknown";
  affected_services: string[];
  evidence_refs: string[];               // AgentStep ids
}

interface RemediationAction {
  id: string; incident_id: string;
  action: string;                        // e.g. "restart_container"
  target: string;                        // service name
  params: Record<string, unknown>;
  reason: string;
  risk: "low" | "medium" | "high";
  approval: Approval;                    // from project policy
  status: ActionStatus;
  dry_run: string;                       // what will happen, human readable
  result: string | null;
  decided_by: string | null; decided_at: string | null;
  executed_at: string | null;
  created_at: string;
  run: number;                           // investigation run that proposed it
}

interface Postmortem {
  id: string; title: string; project: string | null; service: string | null;
  incident_id: string | null; category: RCA["category"];
  symptoms: string; root_cause: string; resolution: string;
  markdown: string;                      // full document
  tags: string[]; created_at: string; source: "generated" | "seed" | "manual";
}
interface PostmortemMatch { postmortem_id: string; title: string; score: number; }
```

## Remediation action catalog
Backend implements all of these via the Docker SDK. Profiles may only allowlist names from here.

| action | params | risk |
|---|---|---|
| `restart_container` | – | low |
| `start_container` | – | low |
| `stop_container` | – | high |
| `flush_redis_keys` | `{pattern: string}` (default `*`) | medium |
| `kill_idle_pg_connections` | `{idle_seconds: number}` (default 60) | low |
| `scale_service` | `{replicas: number}` | medium |
| `rollback_image` | `{image: string}` (previous tag) | high |
| `open_pull_request` | `{title, body, branch, files}` | medium |
| `noop_escalate` | `{message}` | low |

`GET /catalog/actions` → `{action, description, params_schema, risk}[]`.

## Endpoints

### Health & meta
- `GET /health` → `{status, version, docker: bool, llm: "openai"|"anthropic"|"gemini"|"local"|"offline", llm_providers: string[], qdrant: bool, prometheus: bool}`

### Incidents
- `GET /incidents?status=&project=&severity=&q=&limit=50&offset=0` → `Incident[]`
  `status` and `severity` accept a comma list (`status=open,investigating`); `status=active` means
  every non-final status (`open, investigating, awaiting_approval, remediating, verifying`).
- `GET /incidents/{id}` → `IncidentDetail`
- `POST /incidents/{id}/investigate` → re-run the agent graph → `IncidentDetail`.
  A re-run **replaces** the previous run in `IncidentDetail`: `steps` and `actions` only contain the
  latest run (`run` field), `rca`, `similar_postmortems` and `postmortem_id` are reset, and the old
  run's pending actions become `rejected` ("superseded"). Older runs stay in the database and are
  still listed by `GET /actions` and `GET /audit`.
- `POST /incidents/{id}/resolve` `{note?}` → mark resolved by human
- `POST /incidents/{id}/check-pr` `{deployed?: boolean}` → `{pr_state: "open"|"merged"|"closed"|"unknown", resolved: boolean, detail: string}`.
  Looks up the incident's fix pull request now (`labels.pull_request`; a watcher also does it every
  `AUTOOPS_PR_WATCH_INTERVAL_SECONDS`, default 20). Labels set: `pr_state`, `pr_checked_at`, and on the
  first sight of a merge `pr_merged_at`, `pr_merge_sha`, `pr_base_branch`; a Slack note is sent once.
  `GET /health` reports `pr_watch_interval_seconds` and `git_webhook_enabled`.
- `POST /webhooks/git` (instant merge detection; on only when `AUTOOPS_GIT_WEBHOOK_SECRET` is set): the
  repository's own webhook. GitHub (event *Pull requests*, `X-Hub-Signature-256` HMAC of the body) and
  GitLab (*Merge request events*, `X-GitLab-Token` = the secret). Not behind the login or the generic
  webhook token (the route verifies the host's signature). `{event, merged, incidents[]}`; a merged
  PR/MR makes AutoOps check the matching incident immediately.
  A **merge alone never resolves** the incident (merging is not deploying). It resolves
  (`resolved_by: "autoops"`, postmortem written) only when (1) a container for the service was
  **created after the merge** or runs a different image than when the PR was opened (proof of a
  redeploy; `deployed: true` = the human vouches for it) and (2) the service is healthy and the
  alert quiet. An alert going quiet is not proof: the triggering traffic may simply have stopped.
  A PR closed without merging leaves the incident `escalated`.
- `POST /incidents/{id}/escalate` `{note?}`
- `POST /incidents/{id}/actions/{action_id}/approve` `{note?}` → `RemediationAction`
- `POST /incidents/{id}/actions/{action_id}/reject` `{note?}` → `RemediationAction`
- `POST /incidents/manual` `{title, project, service, severity, description}` → `Incident`

- `GET /actions?status=&project=&limit=100` → `(RemediationAction & {incident_title: string;
  incident_severity: Severity; project: string | null; service: string | null})[]`, newest first.
  `status` accepts a comma list; `GET /actions?status=awaiting_approval` is the approval inbox.

### Webhooks (ingestion)
- `POST /webhooks/alertmanager`, `POST /webhooks/grafana`, `POST /webhooks/generic` (unchanged from Phase 1)

### Live events (Server-Sent Events)
- `GET /events/stream` → `text/event-stream` (CORS applies). Each message: `event: <type>`, `data: <json>`.
  A `ping` is sent immediately on connect. When the knowledge agent finishes, the incident's
  `similar_postmortems` are already stored when its `step.updated` (completed) is sent, and an
  `incident.updated` follows right after (refetch the detail to read them).
  Types and payloads:
  - `incident.created` / `incident.updated` → `Incident`
  - `step.updated` → `AgentStep`
  - `action.updated` → `RemediationAction`
  - `rca.ready` → `{incident_id, rca: RCA}`
  - `postmortem.created` → `Postmortem`
  - `service.health` → `ServiceStatus`
  - `ping` every 15 s → `{}`

### Projects (editable from the dashboard; YAML files in `projects/` seed the DB on first start)
```ts
interface ProjectProfile {          // same shape as projects/*.yaml
  project: string; compose_project: string | null; description: string;
  services: Record<string, {container: string; type: string; health: string | null; critical: boolean}>;
  telemetry: {prometheus: string | null; logs: "docker" | "loki"};
  remediation: {action: string; targets: string[]; approval: Approval}[];
  repository: {url: string; default_branch: string; provider: "auto" | "github" | "gitlab";
               token_set?: boolean} | null;
  // provider "auto": github.com -> GitHub, a host containing "gitlab" -> GitLab; a self-hosted
  // host with any other name must say which one it is.
  // write: repository.token?: string — per-project token (write-only; omitted keeps it,
  // "" clears it). Never returned; token_set reflects it. Falls back to the global token of the
  // repository's provider (github_token or gitlab_token); a GitLab repo never uses the GitHub token.
  enabled: boolean;                 // monitoring on/off
  mode_override: Mode | null;       // per-project override of global mode
}
interface ServiceStatus {
  project: string; service: string; container: string;
  state: "running" | "exited" | "restarting" | "paused" | "missing" | "unknown";
  health: "healthy" | "unhealthy" | "starting" | "none";
  cpu_percent: number | null; memory_bytes: number | null; memory_limit_bytes: number | null;
  restart_count: number; image: string | null; uptime_seconds: number | null;
  open_incidents: number;
}
```
- `GET /projects` → `ProjectProfile[]`
- `GET /projects/{p}` → `ProjectProfile`
- `POST /projects` (body ProjectProfile) → create; `PUT /projects/{p}` → replace; `DELETE /projects/{p}`
- `GET /projects/{p}/services` → `ServiceStatus[]` (live from Docker)
- `GET /projects/{p}/services/{s}/logs?tail=200` → `{lines: string[]}`
- `POST /projects/discover` `{compose_project: string}` → draft `ProjectProfile` built from running containers' compose labels
- `GET /docker/compose-projects` → `{name, containers: number}[]`

### Settings (global, editable from the dashboard; DB overrides env)
```ts
interface Settings {
  mode: Mode;
  auto_remediation_enabled: boolean;      // master kill-switch
  max_auto_actions_per_hour: number;      // rate limit for autonomous actions
  verification_timeout_seconds: number;   // verifier wait before escalating
  investigation_log_lines: number;        // logs agent tail size
  dedupe_window_minutes: number;
  llm: {
    provider: "openai";
    api_key_set: boolean;                 // OpenAI key; never returns the key
    model_fast: string; model_reasoning: string; model_code: string; embed_model: string;
    temperature: number;                  // OpenAI / local only: Claude and Gemini use their defaults
    // multi-provider view (docs/LLM_PROVIDERS.md); all of it optional on PUT
    providers: Record<"openai" | "anthropic" | "gemini", {
      id: string; label: string; host: string; key_url: string;
      embeddings: boolean;                // false for anthropic
      api_key_set: boolean; api_key_source: KeySource;
      base_url: string | null;            // custom endpoint (openai: same as llm.base_url)
    }>;
    roles: Record<"fast" | "reasoning" | "code", {
      provider: "openai" | "anthropic" | "gemini"; model: string; help: string;
      effective_provider: string | null;  // what really answers (null = rule-based)
      effective_model: string | null;
      fallback: boolean;                  // the chosen provider has no key: another one answers
      warning: string | null;
    }>;
    embed: { provider: string; model: string; effective_provider: string | null; // null = local hashing
             effective_model: string | null; note: string };
  };
  integrations: {
    slack_webhook_set: boolean; slack_channel: string | null;
    github_token_set: boolean; gitlab_token_set: boolean;
    github_token_source: KeySource; gitlab_token_source: KeySource;   // "dashboard" | "env" | "none"
  };
  // llm.api_key_source: KeySource too. A value saved in the dashboard overrides .env.
  // mode: "observe" | "approval" | "autonomous". observe = investigate + propose, never execute.
}
// PUT body: same shape but secrets are write-only fields:
// llm.api_key?: string (= llm.providers.openai.api_key), llm.providers?: {openai|anthropic|gemini: {api_key?: string, base_url?: string | null}},
// llm.roles?: {fast|reasoning|code: {provider?, model?}} (a provider without a model gets that provider's preset),
// llm.embed?: {provider?, model?}, integrations.slack_webhook?: string, integrations.github_token?: string, integrations.gitlab_token?: string
// (empty string clears a secret; omitted keeps it)
```
- `GET /settings` → `Settings`
- `PUT /settings` → `Settings` (also `PATCH /settings`, same behaviour). Partial bodies are deep-merged:
  any omitted field (top-level or inside `llm` / `integrations`) and any omitted secret keeps its value.
- `POST /settings/test-llm` → `{ok: boolean, model: string, latency_ms: number, error?: string, provider?: string, models?: string[]}`.
  Body optional: `{provider?: "openai"|"anthropic"|"gemini", role?: "fast"|"reasoning"|"code"}`. Without a provider it
  tests the provider behind the fast role (the original behaviour). With one, that provider alone is tested with
  the model the role would use there, and on success `models` lists what the key can use. Hosted providers are
  never called in `off` / `local` mode (the answer says so). Errors are plain language (`401: the Anthropic (Claude) API key was rejected …`), never a key.
- `GET /settings/models?provider=openai|anthropic|gemini` → `{id: string}[]` (the provider's own model list, cached 60 s, empty when it cannot say)
- `GET /settings/llm-presets` → `{providers: {id: {label, host, key_url, embeddings, defaults: {fast, reasoning, code, embed}, models: string[], embed_models: string[]}}, roles: {fast, reasoning, code: string}}`

### Knowledge base
- `GET /postmortems?q=&project=&limit=` → `Postmortem[]`
- `GET /postmortems/{id}` → `Postmortem`
- `POST /postmortems` `{title, project?, service?, category, symptoms, root_cause, resolution, markdown?, tags?}` → `Postmortem` (embedded in Qdrant)
- `DELETE /postmortems/{id}`
- `POST /postmortems/search` `{query, limit?}` → `PostmortemMatch[]`

### Stats
- `GET /stats?days=7` →
```ts
{
  open_incidents: number; resolved_incidents: number;
  mttr_seconds_avg: number | null; mttr_seconds_p50: number | null;
  autonomy_rate: number;            // resolved_by=autoops / resolved
  actions_executed: number; actions_failed: number;
  by_severity: Record<Severity, number>;
  by_category: Record<string, number>;
  timeseries: { date: string; incidents: number; resolved: number; mttr_seconds_avg: number | null }[];
  // days=1: 24 hourly points, date = ISO hour "2026-11-02T10:00:00Z";
  // otherwise one point per day (oldest first), date = "2026-11-02" (UTC)
  estimated_minutes_saved: number;  // sum(baseline 25 min - mttr) over autoops-resolved
}
```

### Audit
- `GET /audit?limit=100&incident_id=` → `{id, at, actor: "autoops" | "user" | "system", action, target, detail, incident_id}[]`

### Chaos lab (demo)
Scenarios live in `chaos/scenarios/*.yaml`:
```yaml
name: redis-oom
title: Redis out of memory
description: Fills redis to maxmemory so writes fail with OOM errors.
project: demo-target
expected_alerts: [RedisMemoryHigh, HighErrorRate]
expected_fix: flush_redis_keys
inject:                       # executed in order by the backend's chaos runner
  - { type: exec, service: redis, cmd: ["redis-cli", "..."] }
  - { type: stop_container, service: redis }
  - { type: kill_container, service: api }
  - { type: http_load, url: "http://demo-target-api:8000/products", rps: 20, seconds: 60 }
  - { type: sleep, seconds: 5 }
  - { type: set_env_and_recreate, service: api, env: {FOO: bar} }   # optional, may be unsupported
recover:                      # manual reset, same step types
  - { type: start_container, service: redis }
```
- `GET /chaos/scenarios` → `{name, title, description, project, expected_alerts, expected_fix}[]`
- `POST /chaos/scenarios/{name}/run` → `{run_id, started_at}` (runs in background)
- `POST /chaos/scenarios/{name}/recover` → `{ok}`
- `GET /chaos/runs?limit=50` → `{run_id, scenario, project, kind: "inject" | "recover", started_at,
  finished_at, status: "running" | "succeeded" | "failed", incident_ids, log: string[], error}[]`, newest first.

Chaos correlation: any incident created for a project within 10 minutes after an `inject` run on that
project gets labels `scenario` (scenario name) and `chaos_run_id`, and its id is added to the run's
`incident_ids`.

---

# v2 additions (see [DESIGN_V2.md](DESIGN_V2.md))

All v1 endpoints stay. Unless stated, every endpoint below requires an authenticated session.

## Incident.source
`"alertmanager" | "grafana" | "generic" | "docker_events" | "chaos" | "manual"` **`| "log_watch" | "health_probe"`**

## Auth
Cookie `autoops_session` (HttpOnly, SameSite=Lax, signed). Browser calls use `credentials: "include"`;
`EventSource` uses `{ withCredentials: true }`. Scripts may send `Authorization: Bearer <AUTOOPS_API_TOKEN>`.
Unauthenticated requests to protected endpoints get `401 {"detail": "not authenticated"}`.

```ts
POST /auth/login   { password: string } -> { ok: true, expires_at: string }   // 401 on a wrong password, 429 when rate-limited
POST /auth/logout  -> { ok: true }
GET  /auth/me      -> { authenticated: boolean, auth_enabled: boolean }        // public
```

`GET /health` is public. Unauthenticated: `{status, version, auth_required: boolean}`. Authenticated: the
v1 body plus `auth_required`, `lite: boolean` (embedded storage), `llm_mode: "off"|"openai"|"local"`.

## Network (AutoOps joins the project's Docker networks itself; target containers are not touched)
```ts
interface NetworkInfo {
  self_container: string | null;          // AutoOps's own container; null when not containerized
  networks: { name: string; joined: boolean; containers: string[] }[];   // networks used by the project's containers
}
GET  /projects/{p}/network        -> NetworkInfo
POST /projects/{p}/network/join   -> NetworkInfo     // connects AutoOps to every network of the project (idempotent)
POST /projects/{p}/network/leave  -> NetworkInfo     // disconnects (never the shared `autoops-net`)
```
With `AUTOOPS_AUTO_JOIN_NETWORKS=true` a project is joined automatically when saved/enabled and at startup.

## Readiness ("what is missing for this project?")
```ts
type CheckStatus = "ok" | "warn" | "fail" | "skipped";
interface ReadinessCheck {
  id: "containers_found" | "docker_logs" | "network_reachable" | "health_urls" | "metrics"
    | "log_watch" | "repository" | "source_mapping" | "policy" | "llm";
  title: string;
  status: CheckStatus;
  detail: string;                  // what was seen
  fix: string | null;              // plain-language next step when not ok
  action: "join_network" | "open_settings" | "open_project" | null;   // a button the dashboard can offer
}
interface Readiness { project: string; ready: boolean; passed: number; total: number; checks: ReadinessCheck[] }
GET  /projects/{p}/readiness                 -> Readiness
POST /projects/{p}/readiness/test-incident   -> Incident   // a harmless manual test incident (labels.test = "true"); the agents run, no action is executed
```
`ready` = no `fail`. `skipped` = not applicable (e.g. `metrics` without a Prometheus URL; counted as passed).

## Egress ("what leaves my network?")
```ts
interface EgressDestination {
  id: "llm" | "anthropic" | "gemini" | "github" | "gitlab" | "slack";   // llm = OpenAI / the local server
  name: string; host: string | null; purpose: string;
  enabled: boolean;
  data: string[];                  // e.g. ["log excerpts", "metric values", "source files named in a stack trace"]
}
interface EgressCall { at: string; destination: "llm" | "anthropic" | "gemini" | "github" | "gitlab" | "slack"; bytes: number; redactions: number }
interface Egress {
  llm_mode: "off" | "openai" | "local";
  redact: boolean; redact_ips: boolean;
  destinations: EgressDestination[];
  last_calls: EgressCall[];        // newest first, last 50, metadata only (never content)
  totals_24h: { calls: number; bytes: number; redactions: number };
}
GET  /egress -> Egress
POST /egress/redact-preview  { text: string } -> { redacted: string; findings: { kind: string; count: number }[] }
```

## Settings changes
```ts
interface Settings { /* v1 fields */
  llm: { /* v1 fields */
    mode: "auto" | "off" | "openai" | "local";   // "openai" = hosted providers; "hosted" is accepted as an alias
    base_url: string | null;       // the local / compatible endpoint
    api: "responses" | "chat";
    redact: boolean;
  };
}
// PUT/PATCH accept the same new fields.
```
`POST /settings/test-llm` works for every mode (`off` → `{ok: true, model: "rule-based", latency_ms: 0}`).

## Deployments ("Deploy this fix" from the dashboard)

A merged pull request changes the repository, not the running service. When the PR is merged, a human
can start the rollout from the incident and watch it live. Nothing here ever runs on its own: the
click is the approval, and Observe mode refuses it. Design and safety rules: [DEPLOY.md](DEPLOY.md).

```ts
// ServiceSpec (project profile) gains an optional `deploy`:
interface DeployConfig {
  method: "none" | "build" | "pull" | "webhook";   // default "none": AutoOps never deploys it
  context: string;                // build: sub-directory of the repository (default ".")
  dockerfile: string;             // build: relative to `context` (default "Dockerfile")
  image: string | null;           // build: tag to build (default: the tag the container runs);
                                  // pull: the image to pull (required)
  webhook_url: string | null;     // webhook: http(s) URL
  webhook_token_set: boolean;     // webhook: write `webhook_token` (Bearer); never returned, "" clears,
                                  // omitted keeps
  health_timeout_seconds: number; // 1..3600, default 90
  auto_rollback: boolean;         // default true
}

type DeploymentStatus = "queued" | "running" | "succeeded" | "failed" | "rolled_back" | "cancelled";
interface DeployStep { id: "preflight"|"fetch"|"build"|"replace"|"health"|"verify"; title: string;
  status: "pending"|"running"|"done"|"warning"|"failed"|"skipped"; started_at: string|null; finished_at: string|null }
interface Deployment {
  id: string; incident_id: string | null; project: string; service: string; container: string;
  method: "build" | "pull" | "webhook" | "rollback";
  status: DeploymentStatus; steps: DeployStep[];     // steps depend on the method (see DEPLOY.md)
  repo_url: string | null; commit_sha: string | null;
  image_before: string | null; image_after: string | null;
  error: string | null;           // the plain-language reason when it failed / rolled back / was cancelled
  auto_rollback: boolean; incident_resolved: boolean; rollback_of: string | null;
  started_by: string; created_at: string; started_at: string | null; finished_at: string | null;
  duration_seconds: number | null;
  can_rollback: boolean; can_cancel: boolean;      // cancel is possible only before the container is replaced
  log: string | null;             // only on GET /deployments/{id}; redacted, capped at 2 MB
}
interface DeployPlan {            // what the button would do (the confirm dialog) and whether it can
  can_deploy: boolean; reason: string | null;
  reason_code: "ok"|"observe"|"no_config"|"no_pr"|"no_repo"|"no_service"|"no_docker"|"not_merged"|"in_progress"|"resolved";
  incident_id: string; project: string | null; service: string | null; container: string | null;
  method: "none"|"build"|"pull"|"webhook"; repo_url: string | null; commit: string | null; branch: string | null;
  context: string | null; dockerfile: string | null; image: string | null; image_before: string | null;
  webhook_host: string | null; auto_rollback: boolean; health_timeout_seconds: number;
  downtime_note: string | null; active_deployment_id: string | null; latest_deployment_id: string | null;
}
```
- `GET  /incidents/{id}/deploy-plan` → `DeployPlan` (cheap; no Git call; uses the `pr_state` label).
- `POST /incidents/{id}/deploy` → `201 Deployment` (`queued`; it runs in the background). Refusals are `409`
  with `detail: {message, code}` where `code` is a `reason_code` (`observe`, `no_config`, `not_merged`,
  `in_progress`, `no_token`...). It re-checks with the Git host that the PR is really merged.
- `GET  /deployments?incident_id=&project=&limit=` → `Deployment[]` (newest first, no `log`).
- `GET  /deployments/{id}` → `Deployment` with `log` (works after a reload and for a running one).
- `POST /deployments/{id}/rollback` → `201 Deployment` (method `rollback`; restores `image_before`).
- `POST /deployments/{id}/cancel` → `Deployment`; `409` once the container is being replaced.
- SSE: `deployment.updated` (a `Deployment` without `log`) on every step / status change, and
  `deployment.log` `{id, line}` for every log line (already redacted).
- Only one deployment per service at a time (`409 in_progress`). A deployment interrupted by an AutoOps
  restart is marked `failed` when AutoOps comes back.
