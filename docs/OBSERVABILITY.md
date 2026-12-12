# Tracing with Langfuse (optional)

Tracing is **off** by default. When on, AutoOps records each incident diagnosis and LLM call in
[Langfuse](https://langfuse.com). Choose Langfuse Cloud or a copy on your own machine. If Langfuse
is down or misconfigured, incidents are handled as usual and only the traces are lost.

Set the variables below in AutoOps' `.env`, then restart AutoOps.

## Cloud

1. Create an account and a project at <https://cloud.langfuse.com>.
2. In the project settings, create API keys.
3. Set:

```
AUTOOPS_TRACING=cloud
AUTOOPS_LANGFUSE_PUBLIC_KEY=pk-lf-...
AUTOOPS_LANGFUSE_SECRET_KEY=sk-lf-...
# only if your project is not in the default region, e.g. the US one:
# AUTOOPS_LANGFUSE_HOST=https://us.cloud.langfuse.com
```

Extra RAM: only the SDK inside the AutoOps process.

## Local (self-hosted)

1. Create the secrets, then start Langfuse (from the repository root):

```
python deploy/langfuse/generate_env.py
docker compose -f deploy/langfuse/docker-compose.yml up -d
```

2. The first start takes a few minutes. It creates the project, its API keys and your login.
3. Set, copying the two keys from `deploy/langfuse/.env` (`LANGFUSE_INIT_PROJECT_PUBLIC_KEY` and
   `LANGFUSE_INIT_PROJECT_SECRET_KEY`):

```
AUTOOPS_TRACING=local
AUTOOPS_LANGFUSE_HOST=http://localhost:3100
AUTOOPS_LANGFUSE_PUBLIC_KEY=pk-lf-...
AUTOOPS_LANGFUSE_SECRET_KEY=sk-lf-...
```

4. Open <http://localhost:3100> and log in with `LANGFUSE_INIT_USER_EMAIL` and
   `LANGFUSE_INIT_USER_PASSWORD` from the same file.

If AutoOps itself runs in Docker, `localhost` means its own container. On Docker Desktop use
`AUTOOPS_LANGFUSE_HOST=http://host.docker.internal:3100`. On Linux, connect the `autoops`
container to the `autoops-langfuse_default` network and use `http://langfuse-web:3000`.

Stop it with `docker compose -f deploy/langfuse/docker-compose.yml down` (add `-v` to delete the
stored traces too). Keep `deploy/langfuse/.env`: the stored data only opens with those values.

Langfuse is published on port 3100, which keeps 3000 free for the dashboard dev server. To change it, set `LANGFUSE_PORT` in
`deploy/langfuse/.env` and match `AUTOOPS_LANGFUSE_HOST`.

### RAM cost

These containers have not been run yet from this repository.

Six containers (web, worker, ClickHouse, Postgres, Redis, MinIO). Memory is capped at about
7.8 GB in total; expect roughly 3 to 4 GB in light use (an estimate, not measured). Give Docker at
least 8 GB. Langfuse's own production advice is higher (4 cores, 16 GB), so these caps suit one
person's traces, not a team. If a container keeps restarting, raise its `mem_limit`. If the
machine is small, use Cloud or leave tracing off.

## What leaves the machine

- **Off:** nothing is sent to Langfuse.
- **Cloud:** trace data goes to Langfuse's servers.
- **Local:** trace data stays on your machine. Langfuse's usage telemetry is disabled in the
  compose file. Docker downloads the images on first start.

Trace data includes prompts (which contain log lines, metrics and service names from your
incident), model answers, model names, token counts, error messages, scores and incident ids.

Before sending, AutoOps replaces recognised secrets (API keys, tokens, passwords, private keys,
credentials in URLs), email addresses and card numbers with `[REDACTED:...]`, and cuts very long
texts. This is pattern matching, not a guarantee: host names, IP addresses, people's names and
unusual secret formats can still be included. If that is not acceptable for Cloud, use Local or
leave tracing off.

This page is only about tracing. The LLM provider you configure receives prompts either way; see
[LLM_PROVIDERS.md](LLM_PROVIDERS.md).

## What a trace looks like

One trace per incident run, named `incident: <alert> on <service>`. Each graph step is a child
(triage, logs, metrics, changes, knowledge, rca, planner, policy, approval, executor, verifier),
with model and tool calls under the step that made them. After you approve a fix, the later steps
join the same trace.
