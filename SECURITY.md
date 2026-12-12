# Security policy

AutoOps can control Docker on the host it runs on, so security reports are taken seriously.

## Reporting a vulnerability

Please **do not open a public issue**. Report privately through the repository's
*Security → Report a vulnerability* page (GitHub) or the equivalent confidential issue (GitLab),
or email the maintainers listed in the repository profile. Include what you found, how to
reproduce it, and the version (`GET /health` shows it). You will get an answer within a few days.

## What is in scope

- Authentication and session handling (login, cookie, API / webhook tokens)
- Anything that lets an unauthenticated or lower-privileged caller run an action, read data, or
  reach the Docker socket
- Secrets leaking into logs, API responses, the LLM, Slack or Git hosts (see `autoops/redact.py`)
- The install / upgrade / uninstall scripts

## Hardening defaults you should know about

- The Docker setups publish the port on `127.0.0.1`. `python -m autoops` run directly listens on
  all interfaces; use `uvicorn autoops.__main__:app --host 127.0.0.1` to keep it local. Do not expose AutoOps without a login **and** TLS (see
  [docs/INSTALL.md](docs/INSTALL.md#expose-it-safely)).
- Secrets (LLM key, GitHub / GitLab tokens, Slack webhook) are write-only in the API.
- Only allowlisted actions run; high-risk actions always need a human. In autonomous mode an
  allowlisted low- or medium-risk action can run without a click; a fix pull / merge request must
  still be reviewed and merged by a human. `observe` mode never executes anything.
- `AUTOOPS_LLM_MODE=off` (or `local`) sends nothing to a hosted model. Slack, Git hosts and
  tracing are separate settings; tracing is off by default, and `cloud` sends redacted traces to
  Langfuse ([docs/OBSERVABILITY.md](docs/OBSERVABILITY.md)).
- The Docker socket is root-equivalent on the host. A socket proxy that allows only the needed
  verbs is a recommended extra hardening step.
