# Contributing

Thanks for helping. Please also read the [code of conduct](CODE_OF_CONDUCT.md).

## Set up

```sh
uv sync                                   # Python 3.12+, backend
(cd dashboard && npm ci)                  # Node 24+, dashboard
```

## Check your change

```sh
uv run ruff check . && uv run pytest -q   # backend: offline, no Docker or API keys needed
uv run ruff format --check autoops tests
uv run python -m autoops.triage_agent.evals.run_ci_eval --offline-mock   # CI eval gate
cd dashboard && npx tsc --noEmit && npx eslint . && npm run build
```

`make test` and `make lint` run the backend checks. Tests never call a real LLM, GitHub, GitLab
or Docker: they use the fakes in `tests/fakes.py`.

The eval gate replays recorded model turns through the diagnosis agent and fails if a case gets
worse than `autoops/triage_agent/evals/approved_baseline.json`. It checks the pipeline and grading,
not model quality.

## Principles (please keep them)

1. **Never claim "resolved" without evidence.** A restart, a pull request and a merge are not
   fixes; a healthy, redeployed service is.
2. **Install must stay easy and data must stay inside.** Anything that sends data out is opt-in,
   redacted, and visible on the Data & privacy page.
3. **Nothing is edited in the user's system.** AutoOps observes, joins networks, and acts only
   through allowlisted actions.
4. Every failure shows a plain-language reason in the UI, not a stack trace.

## Adding a Git host

Implement the `GitClient` protocol in `autoops/tools/git.py` (see `gitlab.py` for a small
example), register it in `make_client` / `detect_provider`, and add HTTP-level fake tests like
`tests/test_gitlab.py`.

## Pull requests

Small and focused, with a test. Describe what you verified for real and what you did not.
