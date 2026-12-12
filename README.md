<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg">
    <img alt="AutoOps" src="docs/brand/logo-light.svg" width="260">
  </picture>
</p>

<p align="center"><b>A self-hosted AI on-call engineer for Docker-based projects.</b><br>
It detects incidents, finds the root cause, proposes a fix and checks that the fix worked.</p>

<p align="center">
  <a href="https://github.com/Vyom077/autoops/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Vyom077/autoops/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache--2.0-0d9488"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-0d9488">
</p>

![An incident waiting for approval: agent graph and the proposed fix](docs/screenshots/03-incident-detail.png)

- **Finds the cause** from logs, metrics, recent changes, past incidents and your code.
- **Fixes with guardrails:** low-risk actions can run by themselves, riskier ones wait for you, code bugs become a pull request.
- **Shows its work:** every AI diagnosis is graded, and every incident is one trace in [Langfuse](#agent-evaluation-and-observability).
- **Light:** one process and SQLite. OpenAI, Claude, Gemini, a local model, or no model at all.

- [docs/INSTALL.md](docs/INSTALL.md): **the install**, existing Prometheus/Alertmanager, local models, exposing it, upgrade
- [docs/DESIGN_V2.md](docs/DESIGN_V2.md): the v2 contract (env vars, endpoints, security rules)
- [docs/ONBOARDING.md](docs/ONBOARDING.md): the v1 / demo-stack flow
- [docs/LLM_PROVIDERS.md](docs/LLM_PROVIDERS.md) and [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md): model keys and tracing
- [docs/API.md](docs/API.md): the API contract between the backend and the dashboard

## Quickstart (from a checkout, no Docker build)

You need Python 3.12+ with [uv](https://docs.astral.sh/uv/) and Node (the image builds the dashboard
with Node 26). Docker is needed only to watch containers.

```sh
git clone https://github.com/Vyom077/autoops.git
cd autoops
cp .env.example .env
```

**1. Pick an LLM key** (in `.env`, or later under **Settings** in the dashboard). Any one is enough:

```sh
AUTOOPS_GEMINI_API_KEY=...
# or AUTOOPS_OPENAI_API_KEY=...
# or AUTOOPS_ANTHROPIC_API_KEY=...
```

No key: rule-based diagnosis, and nothing is sent to a model ([providers](docs/LLM_PROVIDERS.md)).

**2. Pick tracing** (in `.env`; [details](docs/OBSERVABILITY.md)):

| Choice | What to set |
|---|---|
| Off (default) | nothing |
| Langfuse Cloud | `AUTOOPS_TRACING=cloud` and your two `AUTOOPS_LANGFUSE_*_KEY` values |
| Local Langfuse | start it first ([steps](docs/OBSERVABILITY.md#local-self-hosted)), then `AUTOOPS_TRACING=local` and its two keys |

**3. Run**

```sh
uv sync
cd dashboard
npm ci
npm run build
cd ..
uv run uvicorn autoops.__main__:app --host 127.0.0.1 --port 8000
```

Open <http://localhost:8000>. The admin password is printed on the first start and kept in
`data/admin-password`. (`uv run python -m autoops` also works, but listens on **all** network
interfaces.)

### What is not verified yet

- **RAM:** about 170 MB was measured on Windows with Docker monitoring and the LLM **off**. It has
  not been measured with them on.
- The image builds and boots the lite stack in CI, and `v2.0.0` is published; Docker Desktop for Mac/Windows is still untested.
- The bundled **local Langfuse** compose file has not been started, and **Langfuse Cloud** has not
  received data. Traces were checked against a separately installed self-hosted Langfuse.

## How it works

```
 monitored project (demo-target, or any Compose project)
   web · api · postgres · redis · qdrant
      │ metrics            │ docker events (die / oom / unhealthy), logs, state
      ▼                    ▼
 Prometheus ─► Alertmanager ─webhook─►  AutoOps (FastAPI: API + dashboard, port 8000)
                                          │
                                          ▼  LangGraph, one run per incident
   triage ─┬─ logs ──────┐
           ├─ metrics ───┤
           ├─ changes ───┼─► RCA ─► planner ─► policy gate ─┬─► executor ─► verifier ─► postmortem
           └─ knowledge ─┘   (only allowlisted actions)     ├─► wait for Approve / Reject
                                                            ├─► linked (a sibling incident already fixed it)
                                                            └─► escalate to a human
          Postgres: incidents, steps, actions, audit · Qdrant: postmortems (the learning loop)
```

- **Root cause:** with a model, an agent reads the collected evidence and may make a few more
  read-only lookups (logs, metrics, container state, datastores, health, commits, past incidents)
  before answering. Rule-based checks grade the answer; if it fails, no action is proposed and a
  human takes over. An optional LLM judge adds a second score that never gates anything. Without a
  model, or if the model fails, rules decide. Code: `autoops/triage_agent/`.
- **Policy gate:** an action runs by itself only in **Autonomous** mode, when it's allowlisted
  as `auto` for that service, the kill switch is on, and the hourly limit isn't reached.
  High-risk actions (`stop_container`, `rollback_image`) always wait for a human.
- **No false fixes:** the verifier rechecks health, the alert and the metric before resolving.
  Code bugs and slow code paths are never "fixed" with a restart. AutoOps opens a pull request (GitHub) or
  merge request (GitLab, gitlab.com or self-hosted) when an LLM key and a Git token are
  configured ([docs/GIT_HOSTS.md](docs/GIT_HOSTS.md)), then lets you deploy the merged fix with one
  click in a live console ([docs/DEPLOY.md](docs/DEPLOY.md)), and otherwise escalates with its diagnosis
  (failing or slowest route, stack trace).
- **Your choice of model:** OpenAI, Anthropic (Claude) and Google Gemini side by side, a model per job
  (fast / reasoning / code / embeddings), automatic fallback, or a local model: [docs/LLM_PROVIDERS.md](docs/LLM_PROVIDERS.md).
- **Works offline:** without any LLM key, rule-based RCA, planning and local embeddings run the
  whole loop. With a key, `gpt-6-luna` / `gpt-6-sol` take over (configurable in Settings).

## Install with Docker (one-liner)

The one-liner pulls a published image; it works only once a release has been published.

```bash
curl -fsSL https://raw.githubusercontent.com/Vyom077/autoops/main/install.sh | sh
```

Then open **http://localhost:8000**, log in with the password the installer prints, click
**Add project**, pick your Compose project, and you are done. What you get:

- **One container and one volume.** API and dashboard in one process; SQLite and an embedded vector store: no Postgres, Qdrant or
  Prometheus to run. Detection comes from Docker events, error bursts in container logs, health
  probes and any alert webhook (Alertmanager, Grafana, anything that can POST JSON).
- **Databases covered:** PostgreSQL, MySQL / MariaDB, MongoDB, Redis and Qdrant get health
  snapshots and safe fixes ([docs/DATABASES.md](docs/DATABASES.md)); AutoOps never sees a
  database password (commands run inside the database container).
- **Nothing changed in your system.** AutoOps joins your project's Docker network itself; your
  compose files and containers are not edited.
- **Login on a loopback-only port** by default (`AUTOOPS_BIND=0.0.0.0` to expose it).
- **Your data stays inside.** `AUTOOPS_LLM_MODE=off` is fully rule-based and sends nothing out;
  `local` uses a model server inside your network; `openai` redacts secrets and personal data
  first. The **Data & privacy** page shows exactly what left, and when.

Details, existing Prometheus / Alertmanager, local models, exposing it safely, upgrade, uninstall
and backup: [docs/INSTALL.md](docs/INSTALL.md). (Until the repository and its images are public,
log in to the registry first: `docker login ghcr.io`.)

### Try the demo (from a checkout)

```bash
git clone https://github.com/Vyom077/autoops.git && cd autoops
make all-up                 # the v1 development stack: AutoOps + monitoring + the demo shop
```

Then **Chaos Lab → Run**, or `make chaos SCENARIO=redis-oom`. The six seeded code bugs and
`make rearm-bugs` are described in [demo-target/bugs](demo-target/bugs/README.md).

> **Version 1** (clone + build, Postgres/Qdrant/Prometheus stack) is preserved on the `v1` branch.

## Screenshots

Shown with the dashboard's built-in demo data.

| | |
|---|---|
| ![Overview](docs/screenshots/01-overview.png) **Overview** | ![Incidents](docs/screenshots/02-incidents.png) **Incidents** |
| ![Services](docs/screenshots/04-services.png) **Services** | ![Knowledge base](docs/screenshots/05-knowledge.png) **Knowledge base** |
| ![Chaos Lab](docs/screenshots/06-chaos-lab.png) **Chaos Lab** | ![Projects](docs/screenshots/07-projects.png) **Projects** |
| ![Policy editor](docs/screenshots/08-project-policy-editor.png) **Policy matrix** | ![Settings](docs/screenshots/10-settings.png) **Settings** |

## Chaos scenarios (measured on the live stack)

| Scenario | What breaks | What AutoOps does | Result |
|---|---|---|---|
| `redis-down` | Redis stopped | `start_container` redis (auto) | fixed in ~25 s |
| `redis-oom` | Redis full, writes fail | flush only `session:bulk:*` (needs approval) | fixed ~15 s after Approve |
| `pg-conn-exhaust` | leaked Postgres connections | kill idle connections (auto) | fixed in ~15 s |
| `api-crash` | API container killed | `start_container` api (auto) | fixed in ~25 s |
| `api-memory-leak` | API OOM-killed | restart api (auto), one action for both alerts | fixed in ~10–20 s |
| `api-error-storm` | corrupted cache entry → 500s | flush only `products:*` (needs approval) | fixed after Approve |
| `code-bug` | ZeroDivisionError on one route | no restart: writes the fix, opens a PR / MR; you merge + deploy, then it resolves | verified on real GitHub; GitLab tested with a fake server only |
| `code-bug-search`, `-order`, `-loyalty`, `-checkout`, `-delivery` | five more bugs (`KeyError`, `TypeError`, `IndexError`, `TypeError`, `ValueError`) | same PR flow; re-arm them any time with `make rearm-bugs` | see [demo-target/bugs](demo-target/bugs/README.md) |
| `api-latency` | slow SQL report | no restart: escalate with the slowest route | handed to a human |

Timings are from alert to verified recovery, in Autonomous mode, with the default 20 s `for:` alert
windows. Alerts take 25–60 s to fire after a failure.

## Onboarding your own project

From the dashboard: **Projects → Discover from Docker**. Pick a running Compose project, review the
generated profile, set the remediation policy matrix (action × service: off / auto / human), and save.

Or by hand:
1. **Profile:** copy `projects/demo-target.yaml` to `projects/<name>.yaml` (loaded on first start;
   after that the dashboard is the source of truth).
2. **Network (for health URLs / metrics):** `scripts/connect-project.sh <compose-project>`, or add the
   external `autoops-net` network to your compose file.
3. **Metrics (optional):** add scrape jobs with `project` and `service` labels to
   `infra/prometheus/prometheus.yml`. The generic alert rules in `infra/prometheus/alerts.yml`
   then apply automatically. Docker crash / OOM / unhealthy events work without any metrics.

Step-by-step, including how to test safely: [docs/ONBOARDING.md](docs/ONBOARDING.md).
Private projects stay on your machine; AutoOps only needs their profile.

## Configuration

Everything an admin needs is in **Settings** in the dashboard, stored in the database and
overriding the environment: mode, kill switch, auto-action rate limit, verification timeout,
log lines, dedupe window, OpenAI / Anthropic / Gemini keys and a model per job, Slack webhook, GitHub and GitLab tokens. The mode is
**Observe** (never acts), **Approval** or **Autonomous**; projects can override it. `.env.example` lists the environment defaults.

## Agent evaluation and observability

An AI that can act on your servers has to show its work and be checked. Both are built into
AutoOps: every diagnosis is graded before anything is proposed, and every incident can be replayed
step by step in [Langfuse](https://langfuse.com).

### The trace: one tree per incident

![Langfuse trace of one incident: every graph step, the agent's model and tool calls, the quality score](docs/screenshots/11-langfuse-trace.png)

*A sample trace with demo data and a stand-in model, so the timings and token counts are not real.*

```
incident: RedisMemoryHigh on redis          score: deterministic 1.00
├─ triage
├─ logs · metrics · changes · knowledge     (run in parallel)
├─ rca
│   └─ triage.diagnose                      the diagnosis agent
│        ├─ llm.reasoning                   "I need the logs"
│        ├─ tool.get_logs                   read-only lookup
│        └─ llm.reasoning                   root cause
├─ planner
│   └─ llm.reasoning                        picks from the allowlist
├─ policy
└─ approval                                 waits for you

incident: RedisMemoryHigh on redis          same trace, after you approve
├─ approval
├─ executor
├─ verifier
└─ resolve
     └─ llm.fast                            writes the postmortem
```

Open any step to see what went in, what came out, how long it took and how many tokens it used.
Secrets and personal data are redacted before a trace is sent ([what leaves the machine](docs/OBSERVABILITY.md#what-leaves-the-machine)).

### Evaluation: how a diagnosis is checked

| Check | When | What it does |
|---|---|---|
| Rule-based score | every AI diagnosis | Is the service real? Do the quoted errors and numbers appear in the evidence? Is confidence reasonable? Below `AUTOOPS_EVAL_THRESHOLD` (0.7), **no action is proposed** and a human takes over |
| LLM judge (optional) | in the background, `AUTOOPS_EVAL_JUDGE=true` | A second score from a model. It never blocks or approves anything |
| Regression gate | in CI | 13 cases, one per chaos scenario; the build fails if a case that passed before now fails |

The score is shown on the incident page, saved in the database and attached to the trace.

```bash
# offline: replays recorded model answers, so it tests the agent loop and grading, not the model
uv run python -m autoops.triage_agent.evals.run_ci_eval --offline-mock
# live: asks your configured model (uses your API quota)
uv run python -m autoops.triage_agent.evals.run_ci_eval
```

The rule-based score compares words and citations. It catches invented details, but it can misjudge
a heavily paraphrased answer, and a passing score does not prove the diagnosis is right.

### Langfuse Cloud or local?

| | **Cloud** | **Local (self-hosted)** | **Off** (default) |
|---|---|---|---|
| Choose it when | your machine is small, or you want to start in minutes | logs must not leave your machine or country | you don't need traces |
| Extra RAM | only the SDK inside AutoOps | about 3–4 GB (six containers) | none |
| Setup | sign up, create two keys | Docker, one script, one `compose up` | nothing |
| Where trace data lives | Langfuse's servers, in the region you pick | your own disk | nowhere |
| Upkeep | none | you update, back up and free disk space | none |

- **Not sure?** Start with Cloud for demo or personal projects.
- **Company or customer logs?** Use Local, unless your organisation approves cloud storage.
- Switching is a few lines in `.env` ([steps](docs/OBSERVABILITY.md)). Old traces stay where they were sent.
- Your LLM provider receives the prompts in all three cases. Tracing does not change that.

Changes are listed in [CHANGELOG.md](CHANGELOG.md). To help out, see [CONTRIBUTING.md](CONTRIBUTING.md)
and the [code of conduct](CODE_OF_CONDUCT.md).

## Development

```bash
make install     # uv sync
make test        # backend tests (offline, SQLite, fakes for Docker/Prometheus/OpenAI/Qdrant)
uv run python -m autoops.triage_agent.evals.run_ci_eval --offline-mock   # diagnosis regression gate
make lint        # ruff
cd dashboard && npm ci && npm run dev:mock    # dashboard dev server (:3000) with built-in demo data
```

## Layout

```
autoops/          backend: api/routes, graph (LangGraph), agents, tools, remediation, knowledge,
                  watchers (docker events, service health), chaos runner
dashboard/        Next.js admin console, exported to static files and served by the API
projects/         one YAML profile per monitored project (seed)
knowledge/        seed postmortems, embedded into Qdrant at startup
chaos/            chaos scenarios + standalone runner
infra/            development stack: AutoOps, Postgres, Qdrant, Prometheus, Alertmanager, cAdvisor
demo-target/      demo shop with realistic failure modes
tests/
docs/
```

**New here?** Start with [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md): diagrams, glossary, every `make` command explained.
