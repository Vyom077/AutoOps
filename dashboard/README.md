# AutoOps dashboard

The admin UI for AutoOps: live incidents, the agent timeline, approvals, services, the knowledge base, the Chaos Lab, project profiles and settings.
It is built on Next.js 16 (App Router) with TypeScript, Tailwind CSS 4, Radix and shadcn-style components, TanStack Query and Recharts.

It talks only to the AutoOps API described in [`../docs/API.md`](../docs/API.md). The typed client is in `lib/api.ts` and the types are in `lib/types.ts`.

## Run

```bash
cd dashboard
npm ci

npm run dev            # http://localhost:3000; uses an API on http://localhost:8000/api
npm run dev:mock       # same, but always uses the in-browser mock ("Demo data")
npm run build          # static export in out/; the AutoOps API process serves it on port 8000
```

| Variable (read at build time) | Meaning |
|---|---|
| `NEXT_PUBLIC_AUTOOPS_API_URL` | API base URL. Default `/api` (same origin); `http://localhost:8000/api` under `npm run dev` |
| `NEXT_PUBLIC_AUTOOPS_MOCK` | `1` always uses the mock, `0` never does (default of a build), `auto` (default of `npm run dev`) uses the mock if `GET /health` can't be reached within 3.5 s |

You can also add `?mock=1` or `?mock=0` to any URL to force the mock on or off.

## Mock mode

`lib/mock/` is a complete in-browser implementation of every endpoint in the API contract. It includes about 14 days of incident history, postmortems, an audit trail, two projects with live container metrics, and settings with write-only secrets.

It also streams the same SSE event types the backend sends:

- One incident is already waiting for approval when the page loads (`redis-oom`).
- Five seconds after load, a live `backend-crashloop` incident starts. It runs through every agent step and fixes itself, because the mode is Autonomous and `restart_container` on `api` is set to Auto.
- Chaos Lab **Run** injects any of the five scenarios. **Approve** and **Reject** resume or escalate the agent graph.
- The mock follows the policy matrix and the mode settings. If you set an action to Human, or switch to Approval mode, the next incident waits for you.

When the mock is in use, a **Demo data** badge shows in the top bar.

## Sign-in (v2)

The API sets an HttpOnly session cookie (`autoops_session`). Every request is sent with `credentials: "include"` and the event stream with `{ withCredentials: true }`, so the API's CORS settings must allow the dashboard origin *with* credentials (explicit origins, never `*`).

- `GET /auth/me` decides: `auth_enabled: false` means no login at all; `authenticated: false` redirects to `/login?next=…`, and you come back to where you were after signing in.
- Any `401` from any call does the same (an expired session).
- The login page shows the 429 / `Retry-After` countdown and where to find the first-run password (installer output, container log, `/data/admin-password`).
- In mock mode the sign-in is simulated and labelled: the password is `demo` (five wrong tries show the rate limit). The session lives in `sessionStorage`; add `?mockauth=0` to turn the login off.

## Add-project wizard and readiness (v2)

`/projects/new` is a six-step wizard: pick a running Compose project, review services (types, health URLs), connect (AutoOps joins the project's Docker networks), safety (policy template and mode), optional repository, readiness checklist with a harmless test incident. The project is saved when you leave step 2, with *Observe only* rules, and updated after steps 4 and 5, so nothing runs by itself before you choose a policy. The templates (`lib/policy-templates.ts`) only generate the normal `remediation` rules. The old editor stays at `/projects/view?name=…` (and `/projects/new/manual`).

The readiness checklist (`components/readiness/`) is used in the wizard, on every project page and as the `x/y ready` badge on project cards. Its buttons map the API's `action`: `join_network` calls `POST /projects/{p}/network/join` and re-checks, `open_settings` opens Settings, `open_project` opens the matching section of the editor.

## Data & privacy (v2)

`/privacy` renders `GET /egress`: a banner that says plainly what leaves your network (green when the AI mode is Off), the destinations, the last outbound calls (metadata only) and a redaction tester backed by `POST /egress/redact-preview`. Settings has the AI mode (Auto, Off, OpenAI, Local model), the local base URL and API style, and the redaction switch.

## Real time

`lib/live.ts` opens `GET /events/stream` with `EventSource`, or subscribes to the mock bus, and writes each event into the TanStack Query cache:

- `incident.*` updates the incident detail and every list.
- `step.updated`, `action.updated`, `rca.ready` and `postmortem.created` patch the incident detail.
- `service.health` patches the services list.

The activity feed and toasts are built from the same events. Nothing polls, except the health check (every 30 s) and the logs drawer when it is set to "follow".

## How it is served

The build is a static export (`output: "export"`): there is no Node server at runtime. The root `Dockerfile` builds it and copies `out/` into the AutoOps image; `autoops/api/dashboard.py` serves it (set `AUTOOPS_DASHBOARD_DIR` to serve another folder). Because ids are only known at runtime, pages for one record take a query parameter (`/incidents/view?id=…`, see `lib/routes.ts`); the server redirects `/incidents/<id>` style links to them.

## Quality

```bash
npm run lint        # eslint (next/core-web-vitals + typescript)
npm run typecheck   # tsc --noEmit
npm run build
# smoke test: build, start AutoOps (uv run python -m autoops), then:
BASE_URL=http://localhost:8000 npm run test:smoke -- --screenshots   # writes screenshots/*.png
```

The smoke test uses the globally installed `playwright` package. It signs in (including the wrong-password and rate-limit paths), opens every page in mock mode and checks the heading and that there are no console or page errors, runs the Add-project wizard end to end, fixes a failing readiness check, exercises the privacy page and the redaction tester, checks the incident sources and hidden labels, the first-run empty state and sign-out, checks that the incident timeline, the wizard and the privacy page do not overflow at tablet and desktop widths, approves the pending action and watches the incident resolve. Run it against a production mock build: `npm run build:mock`, then restart AutoOps.

## Layout

```
app/                    routes: / login incidents incidents/view services knowledge knowledge/view
                        deployments deployments/view chaos projects projects/view projects/new projects/new/manual audit privacy settings
components/ui/          shadcn-style primitives (Radix)
components/layout/      sidebar, top bar (mode switch, live status), ⌘K command palette
components/incident/    agent graph, live timeline, evidence, RCA, remediation plan, postmortem
components/overview/    KPIs, approval queue, activity feed, service health grid, first-run call to action
components/wizard/      the Add-project wizard
components/readiness/   readiness checklist and the x/y badge
components/privacy/     egress banner and redaction tester
lib/api.ts types.ts     typed API client (docs/API.md)
lib/live.ts             SSE → query cache
lib/mock/               in-browser mock backend and incident simulator
```

TypeScript is pinned to 6.0.x. TypeScript 7.0 (the native compiler) works for `tsc` and `next build`, but `typescript-eslint` doesn't support it yet (its peer range is `<6.1`), so `npm run lint` would fail.
