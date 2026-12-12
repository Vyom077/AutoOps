# Install AutoOps

New to Docker or `make`? Read [HOW_IT_WORKS.md](HOW_IT_WORKS.md) first: diagrams, a glossary and
every command explained.

There are two ways to run AutoOps:

| | For | Command | Needs git/make? |
|---|---|---|---|
| **A. Product install** | a customer / any server (needs a published release) | the one-liner below | no |
| **B. From a checkout** | development and the demo | `git clone ...` then `make lite-demo` | yes |

### B. From a checkout (what the commands do)

```sh
git clone https://github.com/Vyom077/autoops.git && cd autoops
make lite-demo          # builds the image from this code, starts AutoOps + loads demo profile/scenarios
make lite-password      # prints the login password; then open http://localhost:8000
make demo-up            # (optional) start the demo shop so there is something to break
```

Update later: `git pull origin main && make lite-demo`. Stop: `make lite-down` (data is kept).
After merging an AutoOps fix PR into the demo shop, press **Deploy this fix** on the incident
([DEPLOY.md](DEPLOY.md)), or deploy it by hand with
`docker compose -f demo-target/docker-compose.yml up -d --build api`.

## A. The product install

AutoOps runs as **one container** (API and dashboard in one process, port 8000) with **one data
volume**. It does not touch
your project's compose files or networks: you add a project from the dashboard and AutoOps joins
that project's Docker network itself.

## The one-liner

It pulls `ghcr.io/vyom077/autoops`, so it works only after a release is published.
The image build for this single-container layout has not been run yet.

```sh
curl -fsSL https://raw.githubusercontent.com/Vyom077/autoops/main/install.sh | sh
```

You need: Docker Engine (or Docker Desktop) with the **Compose v2** plugin, access to the Docker
daemon (docker group or `sudo`), and `curl` or `wget`. No git clone, no build.

It prints something like:

```
  Open:      http://localhost:8000
  Password:  <generated on first start>
```

Then: **1.** open the URL and log in. **2.** **Add project** and pick your Compose project.
**3.** Done. Check the readiness list, then stop a container to watch AutoOps work.

### What the installer does

1. Checks `docker`, `docker compose` (v2) and daemon access, and says exactly what is missing.
2. Creates `~/autoops` (change with `--dir`) with `docker-compose.yml` and `.env`, downloaded from
   this repository. `.env` gets a generated `AUTOOPS_SECRET_KEY`; an existing `.env` is never overwritten.
3. Pulls the image, runs `docker compose up -d`, waits for the API health check.
4. Prints the URL and the first-run admin password (also stored in the volume at
   `/data/admin-password`, and printed once in `docker compose logs autoops`).

It is safe to re-run. It opens the port on `127.0.0.1` only (this machine) unless you say otherwise.

### Options

Pass them after `sh -s --`, for example
`curl -fsSL …/install.sh | sh -s -- --full --version 1.0.0`.

| Option | Meaning |
|---|---|
| `--dir DIR` | install directory (default `$HOME/autoops`) |
| `--version V` | image tag, e.g. `1.0.0` (default `latest`) |
| `--ref REF` | git ref to download the compose files from (default `main`; use a tag such as `v1.0.0`) |
| `--full` | also run Prometheus + Alertmanager + cAdvisor (see below) |
| `--bind ADDR` | publish the port on `ADDR` (default `127.0.0.1`); `0.0.0.0` exposes AutoOps to your network |
| `--host NAME` | public host name or IP used in the printed URL and notification links when bound off loopback |
| `--llm-key KEY` | OpenAI API key. Without it AutoOps runs rule-based and nothing leaves your network. Anthropic (Claude) and Gemini keys, and a model per job, are added in the dashboard: [LLM_PROVIDERS.md](LLM_PROVIDERS.md) |
| `--no-start` | only write the files |

Tokens for code-fix pull requests (GitHub) and merge requests (GitLab, gitlab.com or self-hosted) are
best added in the dashboard (Settings → Integrations); see [GIT_HOSTS.md](GIT_HOSTS.md).
To publish this repository under another account, run `sh scripts/set-owner.sh OWNER [REPO]`.

Environment: `AUTOOPS_RAW_URL` (mirror of the repository's raw files), `AUTOOPS_DIR`,
`AUTOOPS_WAIT_SECONDS`, `GITHUB_TOKEN` (see private registries).

### Without the script

```sh
mkdir -p ~/autoops && cd ~/autoops
curl -fsSLO https://raw.githubusercontent.com/Vyom077/autoops/main/deploy/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/Vyom077/autoops/main/deploy/.env.example -o .env
docker compose up -d
docker compose exec autoops cat /data/admin-password
```

## Ports, configuration, files

| | |
|---|---|
| Dashboard | `http://localhost:8000` (`AUTOOPS_API_PORT`) |
| API + Swagger | same port: `/api`, `/api/docs`; `/health` and `/webhooks/*` also at the root |
| Data | named volume `autoops-data` mounted at `/data`: `autoops.db` (SQLite), `qdrant/` (embedded), `secret.key`, `admin-password` |
| Config | `~/autoops/.env`: every variable is documented in `deploy/.env.example`. Apply changes with `docker compose up -d` |

Install-only variables (compose, not the app): `AUTOOPS_IMAGE_REPO`, `AUTOOPS_VERSION`,
`AUTOOPS_BIND`, `AUTOOPS_API_PORT`, `AUTOOPS_DOCKER_SOCKET`.

The dashboard is static files served by the same process and calls `/api` on the same address, so
browsing from another machine needs no API URL setting. Upgrading from the older two-container
layout: `upgrade.sh` removes the old dashboard container (`--remove-orphans`); if your `.env` sets
`AUTOOPS_DASHBOARD_URL` to port 3000, change it to the API port.

## Reuse the Prometheus / Alertmanager / Grafana you already have

AutoOps needs none of them: it detects crashes, OOM kills, unhealthy containers, **log error
bursts** and **failing health probes** by itself. If you have them, point them at AutoOps.

**Alertmanager** (also works for Grafana's Alertmanager-compatible contact point):

```yaml
receivers:
  - name: autoops
    webhook_configs:
      - url: http://autoops:8000/webhooks/alertmanager    # same Docker network, or http://<host>:8000/...
        send_resolved: true
        http_config:                                      # only if AUTOOPS_WEBHOOK_TOKEN is set
          authorization:
            type: Bearer
            credentials: <AUTOOPS_WEBHOOK_TOKEN>
```

Other tools can `POST` JSON to `/webhooks/generic` with either `Authorization: Bearer <token>` or
`X-AutoOps-Token: <token>`. Set `AUTOOPS_WEBHOOK_TOKEN` in `.env` as soon as the webhook is
reachable by anything other than localhost.

**Query your Prometheus** for the metrics agent: `AUTOOPS_PROMETHEUS_URL=http://<host-or-container>:9090`
in `.env`. If Prometheus runs in another Compose project, add that project in the dashboard first
so AutoOps joins its network, then use the container name. Leave it empty to skip metrics.

### The bundled monitoring stack (`--full`)

`install.sh --full` adds Prometheus, Alertmanager (already wired to AutoOps) and cAdvisor, with
config in `~/autoops/monitoring/` (edit `prometheus.yml` to add scrape jobs with `project` and
`service` labels). Optional servers instead of the embedded SQLite / Qdrant:

```sh
# in ~/autoops/.env
COMPOSE_PROFILES=postgres,qdrant
AUTOOPS_DATABASE_URL=postgresql+asyncpg://autoops:autoops@postgres:5432/autoops
AUTOOPS_QDRANT_URL=http://qdrant:6333
```

On hosts where containerd lives elsewhere (docker-in-docker), set `CADVISOR_CONTAINERD_SOCKET`.

## Expose it safely

The default binds to `127.0.0.1`, so nothing is reachable from your network. AutoOps can control
Docker on its host: **never publish it without a login and TLS.**

Preferred: keep the ports on loopback and put a TLS reverse proxy in front.

```
# Caddy: automatic HTTPS
autoops.example.com {
    reverse_proxy 127.0.0.1:8000     # SSE (/api/events/stream) works as-is; do not buffer it
}
```

```
# nginx (inside a TLS server block)
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;             # server-sent events
}
```

Then set the public name in `.env`, so links in notifications work:

```sh
AUTOOPS_DASHBOARD_URL=https://autoops.example.com
```

Cookie note: the session cookie is `HttpOnly` and `SameSite=Lax`. The dashboard and the API share
one origin, so no CORS setting is needed.

Direct exposure (only on a trusted network): `--bind 0.0.0.0` (or `AUTOOPS_BIND=0.0.0.0` in `.env`).
The login is then the only protection; set your own `AUTOOPS_ADMIN_PASSWORD` and firewall the port.

## Local model (nothing leaves your network)

```sh
# ~/autoops/.env
AUTOOPS_LLM_MODE=local
AUTOOPS_OPENAI_BASE_URL=http://host.docker.internal:11434/v1    # Ollama on the Docker host
# vLLM / LM Studio / llama.cpp server:  http://vllm.internal:8000/v1
AUTOOPS_MODEL_FAST=llama3.1:8b
AUTOOPS_MODEL_REASONING=llama3.1:70b
AUTOOPS_LLM_API=chat                  # default for local
```

On Linux, `host.docker.internal` needs `extra_hosts: ["host.docker.internal:host-gateway"]` on the
`autoops` service in a `docker-compose.override.yml` next to the compose file, or use the host's IP.
`AUTOOPS_LLM_MODE=off` is rule-based only: nothing leaves at all. Redaction (`AUTOOPS_REDACT=true`)
removes secrets and personal data before any payload leaves; `GET /api/egress` lists
every outbound call and the counters.

**What leaves your network**: only the LLM endpoint you configure (none in `off` / `local` mode),
GitHub if you give a token (pull requests), and Slack if you configure it. No telemetry. `GET /api/egress` (and the
dashboard's privacy view) shows it live. If you turn tracing on, traces also go to Langfuse
([OBSERVABILITY.md](OBSERVABILITY.md)); it is off by default.

## Upgrade, uninstall, backup

```sh
curl -fsSL https://raw.githubusercontent.com/Vyom077/autoops/main/upgrade.sh | sh    # pull, recreate, keep data
sh upgrade.sh --version 1.1.0        # (if you downloaded it) pin a version

curl -fsSL https://raw.githubusercontent.com/Vyom077/autoops/main/uninstall.sh -o uninstall.sh
sh uninstall.sh                      # stop + remove containers, KEEP the data volume
sh uninstall.sh --purge              # also delete the data (asks you to type "delete")
```

`upgrade.sh` and `uninstall.sh` default to `~/autoops` (use `--dir`). They only touch the AutoOps
compose project: your other containers and networks stay as they are. The shared `autoops-net`
network (used by the v1 dev stack and `scripts/connect-project.sh`) is left alone unless you pass
`--remove-network`.

Backup and restore of the data volume:

```sh
docker run --rm -v autoops-data:/data -v "$PWD":/backup alpine tar czf /backup/autoops-data.tgz -C /data .
# restore into a fresh volume:
docker run --rm -v autoops-data:/data -v "$PWD":/backup alpine sh -c 'cd /data && tar xzf /backup/autoops-data.tgz'
```

## Chaos Lab and the demo shop (optional)

A normal install starts with no projects and an empty Chaos Lab: those belong to the bundled demo
shop. From a checkout, `make lite-demo` adds the demo project profile and the chaos scenarios
(including the six seeded code bugs, see `demo-target/bugs/`) to a lite install. Projects you
already added are never overwritten. Start the shop itself with `make demo-up`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Docker Compose v2 is missing` | install the Compose plugin; the old `docker-compose` v1 is not supported |
| `Cannot talk to the Docker daemon` | start Docker; add your user to the `docker` group or run with `sudo` |
| Login password lost | `docker compose exec autoops cat /data/admin-password`, or set `AUTOOPS_ADMIN_PASSWORD` in `.env` and `docker compose up -d` |
| Pull fails with `unauthorized` / `denied` | private registry: `docker login ghcr.io` (see below) |
| Port already in use | set `AUTOOPS_API_PORT` in `.env` |
| Rootless Docker | set `AUTOOPS_DOCKER_SOCKET=$XDG_RUNTIME_DIR/docker.sock` |
| Anything else | `docker compose logs --tail 100 autoops` and `docker compose ps` (the container shows `healthy` when ready) |

## Private repository / private packages

The image and the repository are meant to be **public**, so the one-liner works anonymously. If
yours are private:

```sh
echo "$GHCR_TOKEN" | docker login ghcr.io -u <github-user> --password-stdin     # token with read:packages
export GITHUB_TOKEN=<token that can read the repo>                                # for downloading the files
curl -fsSL -H "Authorization: token $GITHUB_TOKEN" \
  https://raw.githubusercontent.com/Vyom077/autoops/main/install.sh | sh
```

The installer sends `GITHUB_TOKEN` when it downloads the compose files. To use your own registry,
mirror the image and set `AUTOOPS_IMAGE_REPO=registry.example.com/autoops` in `.env`.

## Maintainers: publish a release

1. Merge to `main` (CI must be green: tests, shell lint, compose validation, and the **smoke** job
   that builds the image and starts the lite stack).
2. Tag and push: `git tag v1.0.0 && git push origin v1.0.0`.
3. `.github/workflows/release.yml` builds a `linux/amd64` + `linux/arm64` image with Buildx/QEMU and
   pushes `ghcr.io/vyom077/autoops` tagged `1.0.0`, `1.0`, `latest`
   and `sha-<commit>`, then creates a GitHub Release with `install.sh`, `upgrade.sh`,
   `uninstall.sh`, `docker-compose.yml`, `docker-compose.full.yml` and `.env.example` attached.
   Tags with a hyphen (`v1.0.0-rc1`) are pre-releases and do not move `latest`.
4. **Make the package public** (first release only): GitHub, your profile or organisation,
   Packages, the package, Package settings, Change visibility, Public (and link them
   to the repository). Keep the repository public too, or users need the token steps above.
5. Verify from a clean machine: the one-liner, then `docker compose ps`.

`workflow_dispatch` builds and pushes only `sha-…` tags, handy for a test image before tagging.
The workflows have not been exercised on GitHub yet; the first tag is the real test.
