> **Version 2 changes this page.** Installing is now one command and attaching a project is the
> **Add project** wizard (no scripts, no compose edits): see [INSTALL.md](INSTALL.md). The steps below
> are the **v1 / development flow** (clone, `make all-up`, `connect-project.sh`), still useful for
> the demo stack and for the metric-alert setup.

# Run AutoOps locally and attach your own project

## 1. Get it running (about 5–10 minutes the first time)

Requirements: Docker with Compose v2 and `make`. (For development also [uv](https://docs.astral.sh/uv/)
and Node 26.) Linux is what has been tested; Docker Desktop on Mac / Windows is untested.

```bash
git clone https://github.com/Vyom077/autoops.git
cd autoops
cp .env.example .env     # optional; with no LLM key AutoOps runs rule-based
make all-up              # builds + starts AutoOps, its monitoring stack and the demo shop
```

Open **http://localhost:8000** and log in. The password is printed once on the first start
(`docker compose -f infra/docker-compose.yml logs autoops`). Then check it is alive:

```bash
make status
```

Try it: open **Chaos Lab**, click **Run** on `redis-oom`, and watch the incident appear
(about 40 s), the agents work, then **Approve** the fix. Or from the terminal:

```bash
make chaos SCENARIO=redis-oom
make recover SCENARIO=redis-oom
```

To stop everything: `make all-down`. To wipe all data too: `make reset`.

**Mode:** the default is **Approval** (every fix waits for a click). Switch to **Autonomous** in
the top bar to let low-risk fixes run on their own. Start in Approval on a real project.

**Ports** are bound to `127.0.0.1` on purpose: AutoOps can control Docker. Do not expose it to a
network without TLS ([INSTALL.md](INSTALL.md#expose-it-safely)).

## 2. Should AutoOps go inside the project's compose file?

**No. Run it as its own stack** (what `make up` does) and point it at the project. One AutoOps can
watch many projects, and the project's compose file stays untouched. AutoOps only needs:

1. the Docker socket (already mounted), to watch events, read logs and run fixes; and
2. optionally, a shared network (`autoops-net`) to reach health URLs and scrape metrics.

## 3. Attach your project

**Level 1: crash / OOM / unhealthy detection and fixes. No changes to the project.**

1. Start the project normally: `docker compose up -d`.
2. In the dashboard open **Projects → Discover from Docker**, pick the Compose project, review the
   generated profile and **Save**.
3. In the **policy matrix**, decide for each service which actions AutoOps may take:
   `off`, `auto` (runs by itself in Autonomous mode) or `human` (always waits for a click).
   Defaults are conservative: stateless services `auto`, datastores `human`.

That is enough. If a project container dies, is OOM-killed or goes unhealthy, AutoOps opens an
incident, diagnoses it and (per your policy) fixes it. This was tested end to end with a
stand-in project: kill → incident → fix → verified in about 6 seconds, with no network or compose changes.

**Level 2: health URLs and live inspection.** Attach the project's containers to AutoOps's network
(no restart, no compose edit):

```bash
scripts/connect-project.sh <compose-project-name>     # see names with: docker compose ls
```

Then set a `health` URL per service in the project editor, e.g. `http://example-backend:8000/health`
(use the container name). The link lasts until the containers are recreated; to make it permanent
add to the project's compose file:

```yaml
services:
  backend:                       # repeat for each service
    networks: [default, autoops-net]
networks:
  autoops-net:
    external: true
```

**Level 3: metric alerts (error rate, latency, Redis memory, Postgres connections).**

1. The project's backend must expose Prometheus metrics with `http_requests_total{status}` and
   `http_request_duration_seconds` (the demo API shows how), and Redis / Postgres need
   `redis_exporter` / `postgres-exporter` containers (see `demo-target/docker-compose.yml`).
2. Add scrape jobs to `infra/prometheus/prometheus.yml`. The `project` and `service` labels are
   what route the alerts:

```yaml
  - job_name: example-backend
    static_configs:
      - targets: ["example-backend:8000"]
        labels: { project: example, service: backend }
```

3. Reload: `curl -X POST localhost:9090/-/reload`. The generic rules in `infra/prometheus/alerts.yml`
   then apply to the new project.

The `project` label must match the project name you saved in the dashboard, and `service` must be a
service name in its profile.

## 4. Safe way to test on a real project

1. Keep **Approval** mode. Nothing runs without your click.
2. Trigger a harmless failure: `docker stop <project-container>` (not the database).
3. Watch the incident page: evidence, root cause, the plan and its dry-run text. Approve or Reject.
4. Check the **Audit log** for what happened and who decided.
5. Only then consider Autonomous mode, for stateless services only.

## 5. Optional: real models and pull requests

In **Settings**: paste an OpenAI, Anthropic or Gemini API key and press **Test connection**
([LLM_PROVIDERS.md](LLM_PROVIDERS.md)). For code-bug
pull requests also add a GitHub token and allow `open_pull_request` on the service. These
paths are built and covered by tests, but may not have run against the real services yet.

## Code-fix pull requests (GitHub or GitLab)

> Using GitLab (gitlab.com or self-hosted)? Everything below works the same with a *merge request*;
> token setup is in [GIT_HOSTS.md](GIT_HOSTS.md).

For a bug in your own code (a stack trace in the logs), AutoOps can read the failing file from
GitHub, have the model write a minimal fix and open a pull request. A human reviews and merges;
AutoOps never merges. Requirements:

1. An LLM key (OpenAI, Anthropic or Gemini) or a local model.
2. A GitHub **fine-grained token** limited to the one repository, with **Contents: read/write** and
   **Pull requests: read/write**. Put it in `.env` as `AUTOOPS_GITHUB_TOKEN=...` and recreate the
   container (`docker compose -f infra/docker-compose.yml up -d --force-recreate autoops`), or paste
   it in Settings → Integrations.
3. The project's **repository** set in Projects, with the right **branch**: the file named in the
   stack trace must exist on that branch (AutoOps reads the code from it and opens the PR against it).
4. `open_pull_request` allowed for that service in the policy matrix.

If something is missing, the incident's **Planner** and **Escalation** steps say exactly what
("no GitHub token", "branch `main` not found or is empty", "none of the files in the stack trace
exist on that branch", "GitHub refused the request", ...). After the PR opens, the incident stays
open (`escalated`) with a **Fix pull request** card. Review and merge the PR on GitHub; AutoOps
notices the merge within a minute (or press **I merged it: check now**), then waits for the fix to
be **deployed**. To deploy, pull the merged change and rebuild the service
(`git pull`, then e.g. `docker compose -f demo-target/docker-compose.yml up -d --build api`).
AutoOps recognises the deploy because the service's container was created after the merge; if it
cannot see that (no Docker access), press **I deployed it: check now**. Once the new container is
healthy and the alert quiet, the incident resolves itself and its postmortem is written. **Resolve** still works if you would
rather close it by hand.

### "GitHub cannot see the repository" / token problems

GitHub answers **404, not 403**, when a token has no access to a private repository, so a wrong
token looks like a missing branch. Check the token without printing it:

```bash
T=$(grep '^AUTOOPS_GITHUB_TOKEN=' .env | cut -d= -f2-)
curl -s -o /dev/null -w 'repo: %{http_code}\n' -H "Authorization: Bearer $T" https://api.github.com/repos/<owner>/<repo>
curl -s -o /dev/null -w 'branch: %{http_code}\n' -H "Authorization: Bearer $T" https://api.github.com/repos/<owner>/<repo>/branches/<branch>
```

`repo: 404` means the token cannot see the repository. For a repository owned by an
organization, create the token with the **organization** as *Resource owner*, select the
repository, grant Contents + Pull requests read/write, and have an organization owner approve it
if the organization requires that. `repo: 200` with `branch: 404` means the branch is wrong
(change it in Projects → Repository).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Dashboard shows "Demo data" | It could not reach the API. Check `curl localhost:8000/health`; remove `?mock=1` from the URL |
| No incident after a crash | Project not saved, or the container is not in its profile. Check **Projects** |
| cAdvisor keeps restarting | Wrong containerd socket for your host. `make` auto-detects it; on Docker Desktop remove the `cadvisor` service (only the container-memory alert needs it) |
| No metric alerts for your project | No scrape job with `project` / `service` labels (Level 3) |
| `make` fails pulling images | Docker Hub rate limit: `docker login`, retry |
