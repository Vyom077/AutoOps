# AutoOps v2: easy install, data stays inside

The design of version 2: its goals, environment variables, endpoints and security rules. The test
suite checks that every setting is listed here. Version 1 is kept on the `v1` branch.

## Goals (in priority order)

1. **Easiest install into an existing system.** One command, no clone, no build, about 2 minutes.
   One container by default. No edits to the target system's compose files or networks.
2. **Data stays inside the customer's network.** Self-hosted storage, a model choice (off / local /
   OpenAI), redaction before anything leaves, and a clear view of what leaves.
3. **Reuse what exists.** Alertmanager / Grafana / any tool can post to our webhooks; an existing
   Prometheus can be queried. We do not need to bring our own.
4. **Safe on a real network:** login, no open ports by default.

## Deployment shapes

**Lite (default)**: `autoops` (API under `/api` and the static dashboard, port 8000). One named
volume `autoops-data` mounted at `/data` inside `autoops`:

| Path | Content |
|---|---|
| `/data/autoops.db` | SQLite: incidents, steps, actions, audit, settings, projects |
| `/data/qdrant/` | embedded Qdrant (local mode): postmortems |
| `/data/secret.key` | auto-generated session signing key (when `AUTOOPS_SECRET_KEY` unset) |
| `/data/admin-password` | auto-generated first-run admin password (when `AUTOOPS_ADMIN_PASSWORD` unset); also printed once in the container log |

No Postgres, Qdrant, Prometheus, Alertmanager or cAdvisor containers. Detection comes from Docker
events, **log error bursts** and **health probes** (all built in), plus any webhook.

**Full**: Lite plus the monitoring stack (`deploy/docker-compose.full.yml`: Prometheus,
Alertmanager, cAdvisor, optionally Postgres + Qdrant servers). Postgres / Qdrant / Prometheus are
used when their URLs are configured (v1 behaviour stays supported).

## Environment contract (`autoops/config.py`, prefix `AUTOOPS_`)

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` (`/data` in the image) | where SQLite, embedded Qdrant and generated secrets live |
| `DATABASE_URL` | `sqlite+aiosqlite:///{DATA_DIR}/autoops.db` | any SQLAlchemy async URL; Postgres still supported |
| `QDRANT_URL` | empty → **embedded local mode** at `{DATA_DIR}/qdrant` | set to use a Qdrant server |
| `PROMETHEUS_URL` | empty | empty → the metrics agent skips cleanly; set to query an existing Prometheus |
| `AUTH_ENABLED` | `true` | login required |
| `ADMIN_PASSWORD` | generated on first start | the single admin password |
| `SECRET_KEY` | generated on first start | signs session cookies |
| `SESSION_HOURS` | `12` | cookie lifetime |
| `API_TOKEN` | empty | optional static bearer token for scripts / CI (`Authorization: Bearer …`) |
| `WEBHOOK_TOKEN` | empty | if set, `/webhooks/*` require `Authorization: Bearer …` or `X-AutoOps-Token` |
| `LLM_MODE` | `auto` | `auto` (OpenAI if a key is set, else off) · `off` (rule-based, nothing leaves) · `openai` · `local` (OpenAI-compatible server inside the network) |
| `OPENAI_BASE_URL` | empty | the local / compatible server URL (also usable for Azure / proxies) |
| `LLM_API` | `responses` (`chat` for `local`) | `responses` or `chat` (chat-completions with JSON-schema output) |
| `REDACT` | `true` | redact secrets / PII before anything leaves (LLM calls, Slack) |
| `REDACT_IPS` | `false` | also redact IP addresses |
| `LOG_WATCH_ENABLED` | `true` | detect error bursts in container logs |
| `LOG_WATCH_INTERVAL_SECONDS` | `15` | |
| `LOG_ERROR_BURST_THRESHOLD` | `15` | error lines per container within the window that raise `LogErrorBurst` |
| `LOG_ERROR_BURST_WINDOW_SECONDS` | `60` | |
| `HEALTH_PROBE_ENABLED` | `true` | probe the `health` URL of every service that has one |
| `HEALTH_PROBE_INTERVAL_SECONDS` | `15` | |
| `HEALTH_PROBE_FAILURES` | `3` | consecutive failures before `HealthProbeFailing` |
| `AUTO_JOIN_NETWORKS` | `true` | AutoOps connects *itself* to the Docker networks of enabled projects |
| `SELF_CONTAINER` | `$HOSTNAME` | AutoOps's own container id/name (needed to join networks) |

**Dashboard:** a static export served by the API process from `AUTOOPS_DASHBOARD_DIR`. It calls `/api`
on the same origin, and a production build does not use demo data unless asked (`?mock=1`, or
`NEXT_PUBLIC_AUTOOPS_MOCK` at build time).

Existing v1 variables keep working (`OPENAI_API_KEY`, models, `MODE`, `CORS_ORIGINS`, …).
`CORS_ORIGINS` must allow credentials (explicit origins, never `*`).

## New alert types (built-in detectors)

| Alert name | Source (`Incident.source`) | Severity | Labels | When |
|---|---|---|---|---|
| `LogErrorBurst` | `log_watch` | `warning`, `critical` if a traceback / panic is present | `project`, `service`, `container`, `sample` | ≥ threshold error lines in the window (resolves when quiet for one window) |
| `HealthProbeFailing` | `health_probe` | `critical` | `project`, `service`, `url`, `error` | N consecutive failed probes (resolves on the first success) |

They feed the same pipeline as webhooks (`IncidentService.ingest_alerts`), are deduplicated by the
usual fingerprint, and respect `project.enabled`. `Incident.source` gains `"log_watch"` and
`"health_probe"` in `docs/API.md`.

## New endpoints (see `docs/API.md` for shapes; all under `/api`)

- **Auth:** `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`. Everything except `/health`
  (minimal when unauthenticated), `/auth/*` and the webhooks (token-gated) needs the session cookie
  `autoops_session` (HttpOnly, SameSite=Lax, signed) or the static bearer token. Login is
  rate-limited. SSE (`/events/stream`) works with the cookie (`EventSource` with credentials).
- **Network:** `GET /projects/{p}/network`, `POST /projects/{p}/network/join`, `POST /projects/{p}/network/leave`.
- **Readiness:** `GET /projects/{p}/readiness`, `POST /projects/{p}/readiness/test-incident`.
- **Egress:** `GET /egress`, `POST /egress/redact-preview`.
- **Settings** gain `llm.mode`, `llm.base_url`, `llm.api`, `llm.redact`.

## Security rules

- Redaction runs on **every** payload that leaves for the LLM and for Slack; kinds: API keys / tokens
  (`sk-…`, `ghp_…`, `github_pat_…`, `xox…`, `AKIA…`), `Authorization` / Bearer values, JWTs, private
  key blocks, `password=` / `secret=` style assignments, URLs with credentials, emails, card-like
  numbers, optionally IPs. Replacement: `[REDACTED:<kind>]`. Never log payload content, only sizes.
- The generated admin password is shown once (container log + `install.sh` output) and stored in
  `/data/admin-password` (mode 600).
- No telemetry to us. Outbound destinations are exactly: the LLM endpoint, GitHub (PRs, if
  configured), Slack (if configured), nothing else.

## File ownership (parallel work; do not edit other owners' files)

| Owner | Files |
|---|---|
| **core** | `autoops/config.py`, `db.py`, `services.py`, `incidents.py`, `knowledge/*`, `graph/*`, `tools/docker.py`, `tools/health.py`, `watchers/*` (new `log_watcher.py`, `health_prober.py`), `api/routes/projects.py`, `api/routes/health.py`, new `autoops/readiness.py`, `autoops/schemas_ops.py`, `tests/conftest.py`, `tests/test_lite.py`, `tests/test_detectors.py`, `tests/test_network.py`, `tests/test_readiness.py` |
| **security** | new `autoops/auth.py`, `autoops/redact.py`, `autoops/egress.py`, `autoops/llm/*`, `tools/slack.py`, `api/main.py`, `api/routes/auth.py`, `api/routes/egress.py`, `api/routes/settings.py`, `settings_store.py`, `schemas.py`, `tests/test_auth.py`, `tests/test_redact.py`, `tests/test_llm_modes.py` |
| **dashboard** | everything under `dashboard/` |
| **packaging** | root `Dockerfile`, `.dockerignore`, `deploy/**`, `install.sh`, `uninstall.sh`, `upgrade.sh`, `.github/workflows/*`, `docs/INSTALL.md`, `Makefile`, `tests/test_install_scripts.py` |
| **lead** | `README.md`, `docs/*` other than `INSTALL.md`, final integration |

Shared-file rule: `core` may change only the `Incident.source` literal in `autoops/schemas.py`
(one line); `security` owns the rest of that file. Nobody commits or pushes; the lead does.

## Acceptance (the lead checks these at the end)

1. A fresh machine with only Docker: `curl … | sh` → open `http://localhost:8000` → log in with
   the printed password → **Add project** → pick the Compose project → readiness checklist →
   kill a container → incident, diagnosis and fix. No file edited, no clone, no build, no extra
   network command.
2. `docker compose config` valid for lite and full; `bash -n` / shellcheck-clean scripts; install
   scripts tested against a fake `docker`.
3. All tests pass offline; `ruff`, `tsc`, `eslint`, dashboard build and the Playwright smoke test pass.
4. With `LLM_MODE=off` nothing leaves the network, verifiably (`GET /egress` shows zero calls).

## Implemented deviations from the contract (kept for the record)

- One Python process serves the API and the statically exported dashboard: no Node server, no second
  container, no `AUTOOPS_PUBLIC_API_URL`.
- The root-cause step is an LLM agent with read-only tools and rule-based quality checks
  (`autoops/triage_agent/`), with offline rules as the fallback.
- Optional Langfuse tracing ([OBSERVABILITY.md](OBSERVABILITY.md)) is an extra outbound destination
  when turned on.
- `REDACT` seeds the `llm.redact` setting, which also governs Slack; `REDACT_IPS` is env-only.
- `create_app(settings, overrides, security=None)` takes an optional `SecuritySettings`; the security
  variables live in `autoops/security_config.py` (same `AUTOOPS_` names and defaults as the table).
- Tests run with `AUTOOPS_AUTH_ENABLED=false` set by the repo-root `conftest.py`; the auth tests turn it on.
- `Incident.source` is a plain string in `schemas.py`; the new values are documented in `API.md`.
- `/health` reports `qdrant` as a boolean (embedded Qdrant counts as configured) and `prometheus` as
  `"not configured"` when unset.
- Extra settings: `AUTOOPS_HEALTH_PROBE_TIMEOUT_SECONDS` (3); `autoops/network.py` holds the join/leave logic.
- A health URL whose host does not resolve from AutoOps is not counted as an outage (it is a
  connectivity problem): readiness offers "Connect AutoOps" instead.
- **Multiple LLM providers** (`autoops/llm/providers.py`, `anthropic_provider.py`, `gemini_provider.py`): OpenAI,
  Anthropic (official `anthropic` SDK, `messages.parse` structured output, no sampling parameters, no forced
  tool use) and Gemini (official `google-genai` SDK, `response_schema`). Each role (fast / reasoning / code) and
  the embeddings choose provider + model (`AUTOOPS_PROVIDER_FAST|REASONING|CODE`, `AUTOOPS_EMBED_PROVIDER`);
  a role whose provider has no key falls back to the next provider with a key, then to rule-based.
  `LLM_MODE=openai` means "hosted providers" (alias `hosted`); `off` and `local` never call a hosted provider.
  New secrets `AUTOOPS_ANTHROPIC_API_KEY`, `AUTOOPS_GEMINI_API_KEY` (+ optional `*_BASE_URL`), write-only with
  `*_set` / `*_source` fields. Egress destinations `anthropic` and `gemini`; redaction runs before every provider.
  Embeddings: Anthropic has none, so the local hashing embedder is used; Qdrant collections are named by
  provider + model (+ `-d<size>` when the same model name changes vector size). Timeline model names are
  `anthropic/<id>` / `gemini/<id>` for the non-OpenAI providers.
- A test incident (`labels.test="true"`) plans but executes nothing, sends no Slack message and writes no
  postmortem; it ends `escalated` so statistics do not count it.
- **Deploying a merged fix** (`autoops/deploy.py`, `autoops/api/routes/deployments.py`, `autoops/tools/archive.py`):
  `Service.deploy` (`method` none/build/pull/webhook, context, dockerfile, image, webhook url + write-only
  token, health timeout, auto-rollback), a `deployments` table (steps JSON + redacted log), SSE events
  `deployment.updated` / `deployment.log`, and `GitClient.archive()` (GitHub tarball, GitLab archive.tar.gz).
  Design choice: the source is fetched from the Git host and sent to the Docker daemon as a build context, so
  AutoOps needs no checkout and no mounted project directory.
- `DockerTool.recreate(image=...)` now keeps only the user's part of the container config when the image
  changes (a container's CMD / ENTRYPOINT / ENV / HEALTHCHECK include the old image's defaults; copying them
  made a rebuilt image's new CMD ignored). Found by running a real build + replace on a real daemon.

