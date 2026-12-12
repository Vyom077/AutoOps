# Changelog

Notable changes to AutoOps. Versions follow [semantic versioning](https://semver.org).

## Unreleased

### Changed
- New logo, tab icon and accent colour; removed decorative gradients and glows from the dashboard.
- New screenshots and README header.

## 2.0.0 - 2026-12-12

### Added
- A diagnosis agent that reads the collected evidence and can make further read-only lookups.
- A quality check on every AI diagnosis; a failing one goes to a human with no action proposed.
- An optional LLM judge, and a regression gate in CI with one case per chaos scenario.
- Optional Langfuse tracing (Cloud or self-hosted): one tree per incident.

### Changed
- One process serves the API and the dashboard. The API moved under `/api`; webhooks and
  `/health` also stay at their old paths.
- The default address is port 8000.
