/**
 * In-browser mock of the AutoOps API (docs/API.md). Serves every endpoint from in-memory state
 * and simulates incidents moving through the agent graph, emitting the same SSE event types the
 * real backend sends. Loaded lazily, only when the dashboard runs in demo/mock mode.
 */
import { ApiError } from "../api";
import type {
  ActionCatalogEntry,
  AgentName,
  AgentStep,
  AuditEntry,
  ChaosScenario,
  Egress,
  EgressCall,
  Incident,
  IncidentDetail,
  IncidentStatus,
  LiveEvent,
  LiveEventMap,
  LiveEventType,
  Postmortem,
  PostmortemCreate,
  ProjectProfile,
  RemediationAction,
  ServiceStatus,
  Settings,
  SettingsUpdate,
  Severity,
  Stats,
} from "../types";
import { SCENARIOS, getScenario, type ScenarioTemplate, type StepTemplate } from "./scenarios";
import { computeReadiness, defaultNetworks, networkInfo, redactPreview } from "./v2";
import { detectProvider } from "../git-provider";
import { registerDeployMock } from "./deploy-mock";
import { PRESETS, PROVIDER_META, PROVIDER_ORDER, ROLES, ROLE_INFO, SUGGESTED_EMBED, SUGGESTED_MODELS, embedNote, modelFor as roleModel, roleWarning, routeEmbed, routeRole, type KeyMap } from "../llm-providers";
import type { LlmRole, ProviderId, ProviderSetting } from "../types";

/* ------------------------------------------------------------------ utils */

function uid(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto && typeof crypto.randomUUID === "function") {
    try {
      return crypto.randomUUID();
    } catch {
      /* insecure context */
    }
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}
const now = () => Date.now();
const iso = (t: number) => new Date(t).toISOString();
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));
const clone = <T>(v: T): T => (v === undefined ? v : (JSON.parse(JSON.stringify(v)) as T));
const rand = (a: number, b: number) => a + Math.random() * (b - a);
const pick = <T>(xs: T[]) => xs[Math.floor(Math.random() * xs.length)];
const MiB = 1024 * 1024;


/* ------------------------------------------------------------------ event bus */

type Listener = (e: LiveEvent) => void;
const listeners = new Set<Listener>();

function emit<K extends LiveEventType>(type: K, data: LiveEventMap[K]) {
  const ev = { type, data: clone(data) } as LiveEvent;
  listeners.forEach((l) => l(ev));
}

export function subscribeMock(l: Listener): () => void {
  listeners.add(l);
  startAmbient();
  return () => listeners.delete(l);
}

/* ------------------------------------------------------------------ static data */

const CATALOG: ActionCatalogEntry[] = [
  { action: "restart_container", description: "Restart the service container (docker restart).", params_schema: {}, risk: "low" },
  { action: "start_container", description: "Start a stopped container.", params_schema: {}, risk: "low" },
  { action: "stop_container", description: "Stop a container.", params_schema: {}, risk: "high" },
  { action: "flush_redis_keys", description: "UNLINK keys matching a pattern.", params_schema: { pattern: { type: "string", default: "*" } }, risk: "medium" },
  { action: "kill_idle_pg_connections", description: "Terminate idle Postgres sessions.", params_schema: { idle_seconds: { type: "number", default: 60 } }, risk: "low" },
  { action: "kill_idle_mysql_connections", description: "Terminate idle MySQL / MariaDB connections.", params_schema: { idle_seconds: { type: "number", default: 60 } }, risk: "low" },
  { action: "kill_slow_mongo_operations", description: "Kill MongoDB operations running longer than a threshold.", params_schema: { seconds: { type: "number", default: 30 } }, risk: "medium" },
  { action: "scale_service", description: "Scale a compose service to N replicas.", params_schema: { replicas: { type: "number" } }, risk: "medium" },
  { action: "rollback_image", description: "Recreate the container from the previous image tag.", params_schema: { image: { type: "string" } }, risk: "high" },
  { action: "open_pull_request", description: "Open a GitHub pull request with a code fix.", params_schema: { title: {}, body: {}, branch: {}, files: {} }, risk: "medium" },
  { action: "noop_escalate", description: "Do nothing automatically; notify a human.", params_schema: { message: { type: "string" } }, risk: "low" },
];

function initialProjects(): ProjectProfile[] {
  return [
    {
      project: "demo-target",
      compose_project: "demo-target",
      description: "Demo shop - nginx web, FastAPI backend, Postgres, Redis, Qdrant.",
      services: {
        web: { container: "demo-target-web", type: "frontend", health: null, critical: false },
        api: { container: "demo-target-api", type: "app", health: "http://demo-target-api:8000/health", critical: true, deploy: { method: "build", context: "demo-target/api", dockerfile: "Dockerfile", image: null, webhook_url: null, health_timeout_seconds: 90, auto_rollback: true } },
        postgres: { container: "demo-target-postgres", type: "postgres", health: null, critical: true },
        redis: { container: "demo-target-redis", type: "redis", health: null, critical: false },
        qdrant: { container: "demo-target-qdrant", type: "qdrant", health: "http://demo-target-qdrant:6333/readyz", critical: false },
      },
      telemetry: { prometheus: "http://prometheus:9090", logs: "docker" },
      remediation: [
        { action: "restart_container", targets: ["api", "web", "qdrant"], approval: "auto" },
        { action: "restart_container", targets: ["redis", "postgres"], approval: "human" },
        { action: "flush_redis_keys", targets: ["redis"], approval: "human" },
        { action: "kill_idle_pg_connections", targets: ["postgres"], approval: "auto" },
        { action: "rollback_image", targets: ["api"], approval: "human" },
        { action: "open_pull_request", targets: ["api"], approval: "human" },
      ],
      repository: { url: "https://github.com/Vyom077/autoops", default_branch: "main", token_set: true },
      enabled: true,
      mode_override: null,
    },
    {
      project: "ledger",
      compose_project: "ledger",
      description: "Internal billing service - FastAPI backend, Celery worker, Postgres, Redis.",
      services: {
        frontend: { container: "ledger-frontend", type: "frontend", health: null, critical: false },
        backend: { container: "ledger-backend", type: "app", health: "http://ledger-backend:8000/healthz", critical: true },
        worker: { container: "ledger-worker", type: "worker", health: null, critical: false },
        postgres: { container: "ledger-postgres", type: "postgres", health: null, critical: true },
        redis: { container: "ledger-redis", type: "redis", health: null, critical: false },
      },
      telemetry: { prometheus: "http://prometheus:9090", logs: "docker" },
      remediation: [
        { action: "restart_container", targets: ["backend", "worker", "frontend"], approval: "auto" },
        { action: "kill_idle_pg_connections", targets: ["postgres"], approval: "human" },
        { action: "scale_service", targets: ["worker"], approval: "human" },
      ],
      repository: null,
      enabled: true,
      mode_override: "approval",
    },
  ];
}

const IMAGES: Record<string, string> = {
  web: "nginx:1.29-alpine",
  api: "demo-target-api:1.4.0",
  postgres: "postgres:17-alpine",
  redis: "redis:7.4-alpine",
  qdrant: "qdrant/qdrant:v1.15.4",
  frontend: "ledger-frontend:2.3.1",
  backend: "ledger-backend:2.3.1",
  worker: "ledger-backend:2.3.1",
};
const BASE: Record<string, { cpu: number; mem: number; limit: number }> = {
  web: { cpu: 0.4, mem: 14, limit: 128 },
  api: { cpu: 6, mem: 168, limit: 512 },
  postgres: { cpu: 3, mem: 92, limit: 1024 },
  redis: { cpu: 1.2, mem: 24, limit: 128 },
  qdrant: { cpu: 1.8, mem: 210, limit: 1024 },
  frontend: { cpu: 0.3, mem: 22, limit: 256 },
  backend: { cpu: 4.1, mem: 240, limit: 1024 },
  worker: { cpu: 11, mem: 310, limit: 1024 },
};

const SEED_POSTMORTEMS: Omit<Postmortem, "id" | "created_at" | "markdown">[] = [
  {
    title: "Redis OOM from unbounded cache keys",
    project: "demo-target",
    service: "redis",
    incident_id: null,
    category: "resource_exhaustion",
    symptoms: "Cart writes failing with OOM command not allowed; RedisMemoryHigh firing.",
    root_cause: "cache:* keys had no TTL and Redis used a noeviction policy.",
    resolution: "Flushed cache:* keys, added a 1h TTL and switched to allkeys-lru.",
    tags: ["redis", "oom", "cache"],
    source: "seed",
  },
  {
    title: "API memory leak after cache flag",
    project: "demo-target",
    service: "api",
    incident_id: null,
    category: "resource_exhaustion",
    symptoms: "api OOMKilled every ~90 s; 502s from nginx.",
    root_cause: "In-process cache enabled without a size bound.",
    resolution: "Restart restored service; LRU bound added in follow-up PR.",
    tags: ["api", "memory-leak", "restart"],
    source: "seed",
  },
  {
    title: "Connection leak from batch job",
    project: "ledger",
    service: "postgres",
    incident_id: null,
    category: "resource_exhaustion",
    symptoms: "too many clients already; backend pool timeouts.",
    root_cause: "Nightly export job opened a connection per row and never closed them.",
    resolution: "Terminated idle sessions; job now uses a pooled session.",
    tags: ["postgres", "connections"],
    source: "seed",
  },
  {
    title: "Broken release rolled back",
    project: "demo-target",
    service: "api",
    incident_id: null,
    category: "bad_deploy",
    symptoms: "Error rate > 50% immediately after deploy.",
    root_cause: "Release referenced a module removed in the same release.",
    resolution: "Rolled back to previous tag; added import smoke test to CI.",
    tags: ["deploy", "rollback"],
    source: "seed",
  },
  {
    title: "Qdrant not ready after host reboot",
    project: "demo-target",
    service: "qdrant",
    incident_id: null,
    category: "dependency_down",
    symptoms: "Search endpoints 503; qdrant /readyz failing.",
    root_cause: "Qdrant started before its volume was mounted and never recovered.",
    resolution: "Restarted qdrant container; added depends_on healthcheck.",
    tags: ["qdrant", "startup", "restart"],
    source: "seed",
  },
  {
    title: "Celery worker stuck on poisoned task",
    project: "ledger",
    service: "worker",
    incident_id: null,
    category: "code_bug",
    symptoms: "Invoice queue depth growing; worker CPU 100%.",
    root_cause: "A malformed invoice triggered an infinite retry loop.",
    resolution: "Restarted worker, dead-lettered the task, fixed retry policy.",
    tags: ["celery", "worker", "queue"],
    source: "seed",
  },
];

function pmMarkdown(p: Pick<Postmortem, "title" | "project" | "service" | "category" | "symptoms" | "root_cause" | "resolution">, extra?: { incident?: IncidentDetail }) {
  const inc = extra?.incident;
  const timeline = inc
    ? inc.steps
        .filter((s) => s.finished_at)
        .sort((a, b) => a.finished_at!.localeCompare(b.finished_at!))
        .map((s) => `| ${new Date(s.finished_at!).toISOString().slice(11, 19)} | ${s.agent} | ${s.title} |`)
        .join("\n")
    : "";
  return `# ${p.title}

**Project:** ${p.project ?? "—"} · **Service:** ${p.service ?? "—"} · **Category:** \`${p.category}\`${inc?.mttr_seconds ? ` · **MTTR:** ${Math.round(inc.mttr_seconds)} s` : ""}

## Summary
${p.symptoms}

## Root cause
${p.root_cause}

## Resolution
${p.resolution}
${
  inc
    ? `
## Timeline (UTC)
| Time | Agent | Step |
|---|---|---|
${timeline}
`
    : ""
}
## Action items
- [ ] Add an alert that fires before the limit is reached
- [ ] Add a regression test / config guard
- [ ] Review the remediation policy for this service
`;
}

/* ------------------------------------------------------------------ state */

interface Secrets {
  api_key: string | null;
  anthropic_api_key: string | null;
  gemini_api_key: string | null;
  slack_webhook: string | null;
  github_token: string | null;
  gitlab_token: string | null;
}

const state = {
  settings: {
    mode: "autonomous",
    auto_remediation_enabled: true,
    max_auto_actions_per_hour: 10,
    verification_timeout_seconds: 120,
    investigation_log_lines: 300,
    dedupe_window_minutes: 15,
    llm: {
      provider: "openai",
      mode: "auto",
      base_url: null,
      api: "responses",
      redact: true,
      api_key_set: true,
      api_key_source: "env",
      providers: undefined,
      roles: {
        fast: { provider: "openai", model: "gpt-6-luna" },
        reasoning: { provider: "openai", model: "gpt-6-luna" },
        code: { provider: "openai", model: "gpt-6-sol" },
      },
      embed: { provider: "openai", model: "text-embedding-3-small" },
      model_fast: "gpt-6-luna",
      model_reasoning: "gpt-6-luna",
      model_code: "gpt-6-sol",
      embed_model: "text-embedding-3-small",
      temperature: 0.2,
    },
    integrations: { slack_webhook_set: false, slack_channel: "#incidents", github_token_set: true, github_token_source: "dashboard", gitlab_token_set: false, gitlab_token_source: "none" },
  } as Settings,
  secrets: { api_key: "sk-demo", anthropic_api_key: null, gemini_api_key: null, slack_webhook: null, github_token: "ghp_demo", gitlab_token: null } as Secrets,
  /** where each hosted key comes from, and the optional custom endpoints */
  keySource: { openai: "env", anthropic: "none", gemini: "none" } as Record<ProviderId, "dashboard" | "env" | "none">,
  baseUrls: { anthropic: null, gemini: null } as Record<"anthropic" | "gemini", string | null>,
  projects: initialProjects(),
  incidents: new Map<string, IncidentDetail>(),
  scenarioOf: new Map<string, string>(),
  postmortems: [] as Postmortem[],
  audit: [] as AuditEntry[],
  services: new Map<string, ServiceStatus[]>(),
  runTokens: new Map<string, number>(),
  networks: new Map<string, { name: string; joined: boolean; containers: string[] }[]>(),
  egress: [] as EgressCall[],
  testIds: new Set<string>(),
  auth: { failures: 0, lockedUntil: 0 },
};

/* ------------------------------------------------------------------ mock session (simulated login) */

const SESSION_KEY = "autoops-mock-session";
const DEMO_PASSWORD = "demo";
let memSession = false;
function authEnabled() {
  try {
    if (typeof window !== "undefined" && new URLSearchParams(window.location.search).get("mockauth") === "0") sessionStorage.setItem("autoops-mock-noauth", "1");
    return sessionStorage.getItem("autoops-mock-noauth") !== "1";
  } catch {
    return true;
  }
}
function sessionActive() {
  try {
    return sessionStorage.getItem(SESSION_KEY) === "1";
  } catch {
    return memSession;
  }
}
function setSession(on: boolean) {
  memSession = on;
  try {
    if (on) sessionStorage.setItem(SESSION_KEY, "1");
    else sessionStorage.removeItem(SESSION_KEY);
  } catch {
    /* storage blocked: fall back to memory */
  }
}

/** Effective LLM destination the way the backend resolves `auto`. */
function llmEffective(): "off" | "openai" | "local" {
  const m = state.settings.llm.mode;
  if (m === "auto") return hostedKeys().openai || hostedKeys().anthropic || hostedKeys().gemini ? "openai" : "off";
  return m;
}

function hostedKeys(): KeyMap {
  return { openai: !!state.secrets.api_key, anthropic: !!state.secrets.anthropic_api_key, gemini: !!state.secrets.gemini_api_key };
}

/** The provider that answers a role right now (hosted mode); "openai" stands for the local server too. */
function answering(role: LlmRole): ProviderId | null {
  const mode = llmEffective();
  if (mode === "off") return null;
  if (mode === "local") return "openai";
  return routeRole(state.settings.llm.roles![role].provider, hostedKeys());
}

function llmDestination(role: LlmRole = "reasoning"): EgressCall["destination"] {
  const p = answering(role);
  return p === "anthropic" || p === "gemini" ? p : "llm";
}

function isLlmDestination(d: EgressCall["destination"]) {
  return d === "llm" || d === "anthropic" || d === "gemini";
}

function recordEgress(destination: EgressCall["destination"], bytes: number, redactions: number) {
  if (isLlmDestination(destination) && llmEffective() === "off") return;
  state.egress.unshift({ at: iso(now()), destination, bytes, redactions: state.settings.llm.redact ? redactions : 0 });
  if (state.egress.length > 50) state.egress.length = 50;
}

function egressView(): Egress {
  const mode = llmEffective();
  const s = state.settings;
  const calls = state.egress.filter((c) => !isLlmDestination(c.destination) || mode !== "off");
  const recent = calls.filter((c) => now() - Date.parse(c.at) < 86400000);
  const llmHost = mode === "openai" ? "api.openai.com" : mode === "local" ? (s.llm.base_url ? new URL(s.llm.base_url).host : "llm.internal:8000") : null;
  return {
    llm_mode: mode,
    redact: s.llm.redact,
    redact_ips: false,
    destinations: [
      {
        id: "llm",
        name: mode === "local" ? "Local model" : "OpenAI",
        host: llmHost,
        purpose: "Diagnosing incidents: root cause analysis and fix planning.",
        enabled: mode === "local" || (mode === "openai" && !!state.secrets.api_key),
        data: ["log excerpts", "metric values", "container and image names", "source files named in a stack trace"],
      },
      ...(["anthropic", "gemini"] as const)
        .filter((p) => hostedKeys()[p])
        .map((p) => {
          const on = mode === "openai";
          const serving = ROLES.filter((r) => answering(r) === p);
          return {
            id: p,
            name: PROVIDER_META[p].label,
            host: state.baseUrls[p] ? new URL(state.baseUrls[p]!).host : PROVIDER_META[p].host,
            purpose: !on ? `Disabled (mode ${mode}): nothing is sent` : serving.length ? `Answers: ${serving.join(", ")}` : "Standby: used only if a provider ahead of it fails or has no key",
            enabled: on,
            data: on
              ? ["log excerpts", "metric values", "container and image names", "source files named in a stack trace", ...(routeEmbed(s.llm.embed!.provider, hostedKeys()) === p ? ["postmortem text for embeddings"] : [])]
              : ["nothing: this provider is not called"],
          };
        }),
      {
        id: "github",
        name: "GitHub",
        host: "api.github.com",
        purpose: "Opening and checking fix pull requests.",
        enabled: state.projects.some((p) => !!p.repository && detectProvider(p.repository.url, p.repository.provider) !== "gitlab") && !!(state.secrets.github_token || state.projects.some((p) => p.repository?.token_set)),
        data: ["repository name", "branch and file changes in the pull request"],
      },
      {
        id: "gitlab",
        name: "GitLab",
        host: "gitlab.com",
        purpose: "Opening and checking fix merge requests.",
        enabled: state.projects.some((p) => p.repository && detectProvider(p.repository.url, p.repository.provider) === "gitlab") && !!(state.secrets.gitlab_token || state.projects.some((p) => p.repository?.token_set)),
        data: ["repository name", "branch and file changes in the merge request"],
      },
      {
        id: "slack",
        name: "Slack",
        host: "hooks.slack.com",
        purpose: "Incident, approval and resolution notifications.",
        enabled: !!state.secrets.slack_webhook,
        data: ["incident title and status", "service name", "link to this dashboard"],
      },
    ],
    last_calls: calls.slice(0, 50),
    totals_24h: recent.reduce((t, c) => ({ calls: t.calls + 1, bytes: t.bytes + c.bytes, redactions: t.redactions + c.redactions }), { calls: 0, bytes: 0, redactions: 0 }),
  };
}

function networksOf(p: ProjectProfile) {
  let nets = state.networks.get(p.project);
  if (!nets) {
    nets = defaultNetworks(p).map((n) => ({ ...n, joined: false }));
    state.networks.set(p.project, nets);
  }
  return nets;
}

function audit(actor: AuditEntry["actor"], action: string, target: string, detail: string, incident_id: string | null = null, at = now()) {
  const e: AuditEntry = { id: uid(), at: iso(at), actor, action, target, detail, incident_id };
  state.audit.unshift(e);
  if (state.audit.length > 1000) state.audit.length = 1000;
  return e;
}

function modelFor(agent: AgentName): string | null {
  if (agent === "policy" || agent === "executor" || agent === "verifier") return null;
  const role: LlmRole = agent === "rca" || agent === "planner" ? "reasoning" : "fast";
  const p = answering(role);
  if (!p) return state.settings.llm.roles![role].model;
  const model = roleModel(role, state.settings.llm.roles![role], p);
  return p === "openai" ? model : `${p}/${model}`; // the timeline says which provider answered
}

function approvalFor(project: string | null, action: string, target: string): "auto" | "human" {
  const p = state.projects.find((x) => x.project === project);
  let result: "auto" | "human" = "human";
  for (const r of p?.remediation ?? []) if (r.action === action && r.targets.includes(target)) result = r.approval;
  return result;
}

function effectiveMode(project: string | null) {
  const p = state.projects.find((x) => x.project === project);
  return p?.mode_override ?? state.settings.mode;
}

function toIncident(d: IncidentDetail): Incident {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { steps, rca, actions, similar_postmortems, postmortem_id, ...inc } = d;
  return inc;
}

function makeStep(incident_id: string, agent: AgentName, t: StepTemplate, status: AgentStep["status"], start: number | null, end: number | null): AgentStep {
  const done = status === "completed";
  return {
    id: uid(),
    incident_id,
    agent,
    title: t.title,
    status,
    started_at: start ? iso(start) : null,
    finished_at: end ? iso(end) : null,
    summary: done ? t.summary : "",
    evidence: done ? t.evidence : [],
    model: modelFor(agent),
    tokens: done ? (t.tokens ?? null) : null,
  };
}

function policySummary(inc: IncidentDetail) {
  const mode = effectiveMode(inc.project);
  const lines = inc.actions.map((a) => {
    const auto = a.approval === "auto" && mode === "autonomous" && state.settings.auto_remediation_enabled;
    if (mode === "observe") return `- \`${a.action} → ${a.target}\` · risk **${a.risk}** → **observe mode: not executed**`;
    return `- \`${a.action} → ${a.target}\` · risk **${a.risk}** · policy **${a.approval}** → ${auto ? "**auto-approved**" : "**needs human approval**"}`;
  });
  return `Mode **${mode}**${state.settings.auto_remediation_enabled ? "" : " (auto-remediation **disabled**)"}.\n${lines.join("\n")}`;
}

function similarFor(tpl: ScenarioTemplate) {
  const seen = new Set<string>();
  return state.postmortems
    .filter((p) => p.service === tpl.incident.service || p.tags.some((t) => tpl.postmortem.tags.includes(t)))
    .sort((a, b) => (a.source === "seed" ? 0 : 1) - (b.source === "seed" ? 0 : 1))
    .filter((p) => (seen.has(p.title) ? false : (seen.add(p.title), true)))
    .slice(0, 3)
    .map((p, i) => ({ postmortem_id: p.id, title: p.title, score: Math.round((0.91 - i * 0.09 - Math.random() * 0.03) * 100) / 100 }));
}

function newIncident(tpl: ScenarioTemplate, startedAt: number, source: Incident["source"]): IncidentDetail {
  const id = uid();
  state.scenarioOf.set(id, tpl.name);
  return {
    id,
    title: tpl.incident.title,
    alert_name: tpl.incident.alert_name,
    project: tpl.project,
    service: tpl.incident.service,
    severity: tpl.incident.severity,
    status: "open",
    source,
    summary: tpl.incident.summary,
    description: tpl.incident.description,
    labels: { alertname: tpl.incident.alert_name, project: tpl.project, service: tpl.incident.service, severity: tpl.incident.severity },
    annotations: { summary: tpl.incident.summary },
    alert_count: tpl.expected_alerts.length,
    started_at: iso(startedAt),
    created_at: iso(startedAt + 1500),
    updated_at: iso(startedAt + 1500),
    resolved_at: null,
    mttr_seconds: null,
    resolved_by: null,
    steps: [],
    rca: null,
    actions: [],
    similar_postmortems: [],
    postmortem_id: null,
  };
}

function makeActions(inc: IncidentDetail, tpl: ScenarioTemplate, at: number): RemediationAction[] {
  return tpl.actions.map((a) => ({
    id: uid(),
    incident_id: inc.id,
    action: a.action,
    target: a.target,
    params: a.params,
    reason: a.reason,
    risk: a.risk,
    approval: approvalFor(inc.project, a.action, a.target),
    status: "proposed",
    dry_run: a.dry_run,
    result: null,
    decided_by: null,
    decided_at: null,
    executed_at: null,
    created_at: iso(at),
  }));
}

/** Builds an incident whose investigation already happened (for history + the seeded approval). */
function buildHistorical(tpl: ScenarioTemplate, startedAt: number, opts: { mttr?: number; resolvedBy?: "autoops" | "human"; stopAtApproval?: boolean; escalated?: boolean }) {
  const inc = newIncident(tpl, startedAt, pick(["alertmanager", "alertmanager", "docker_events", "chaos"] as const));
  const T = tpl.steps(startedAt);
  const s = (agent: AgentName, a: number, b: number) => makeStep(inc.id, agent, T[agent], "completed", startedAt + a * 1000, startedAt + b * 1000);
  inc.steps.push(s("triage", 2, 5), s("logs", 5, 13), s("metrics", 5, 15), s("changes", 5, 10), s("knowledge", 5, 12), s("rca", 15, 24), s("planner", 24, 28));
  inc.rca = { ...tpl.rca, evidence_refs: inc.steps.filter((x) => ["logs", "metrics", "changes"].includes(x.agent)).map((x) => x.id) };
  inc.actions = makeActions(inc, tpl, startedAt + 28000);
  inc.similar_postmortems = similarFor(tpl);
  const policy = s("policy", 28, 29);
  policy.summary = policySummary(inc);
  inc.steps.push(policy);

  if (opts.stopAtApproval) {
    inc.actions.forEach((a) => (a.status = "awaiting_approval"));
    inc.status = "awaiting_approval";
    inc.updated_at = iso(startedAt + 29000);
    return inc;
  }
  if (opts.escalated) {
    inc.actions.forEach((a) => Object.assign(a, { status: "rejected", decided_by: "you", decided_at: iso(startedAt + 120000) }));
    inc.status = "escalated";
    inc.updated_at = iso(startedAt + 120000);
    return inc;
  }
  const mttr = opts.mttr ?? 60;
  const human = opts.resolvedBy === "human" || inc.actions.some((a) => a.approval === "human");
  const execAt = Math.max(30, mttr - 26);
  inc.actions.forEach((a) =>
    Object.assign(a, {
      status: "succeeded",
      result: tpl.actions.find((x) => x.action === a.action)?.result ?? "ok",
      decided_by: human ? "you" : "autoops",
      decided_at: iso(startedAt + (execAt - 1) * 1000),
      executed_at: iso(startedAt + execAt * 1000),
    }),
  );
  inc.steps.push(s("executor", execAt, execAt + 4), s("verifier", execAt + 4, mttr), s("postmortem", mttr, mttr + 6));
  inc.status = "resolved";
  inc.resolved_at = iso(startedAt + mttr * 1000);
  inc.mttr_seconds = mttr;
  inc.resolved_by = opts.resolvedBy ?? "autoops";
  inc.updated_at = iso(startedAt + (mttr + 6) * 1000);
  return inc;
}

/* ------------------------------------------------------------------ seed */

function seedServices() {
  for (const p of state.projects) {
    state.services.set(
      p.project,
      Object.entries(p.services).map(([name, spec]) => {
        const b = BASE[name] ?? { cpu: 2, mem: 64, limit: 512 };
        return {
          project: p.project,
          service: name,
          container: spec.container,
          state: "running",
          health: spec.health || ["postgres", "redis", "api", "backend", "qdrant"].includes(name) ? "healthy" : "none",
          cpu_percent: b.cpu,
          memory_bytes: b.mem * MiB,
          memory_limit_bytes: b.limit * MiB,
          restart_count: name === "api" ? 2 : 0,
          image: IMAGES[name] ?? `${p.project}-${name}:latest`,
          uptime_seconds: Math.round(rand(3, 9) * 86400),
          open_incidents: 0,
        } satisfies ServiceStatus;
      }),
    );
  }
}

let seeded = false;
function seed() {
  if (seeded) return;
  seeded = true;
  seedServices();
  const base = now();
  // networks: demo-target is already connected; ledger is not (readiness shows the join_network fix)
  for (const p of state.projects) {
    const nets = networksOf(p);
    if (p.project === "demo-target") nets.forEach((n) => (n.joined = true));
  }
  // a few outbound calls over the last hours (metadata only), newest first
  state.egress = [
    ...[0.2, 0.9, 1.6, 3.1, 5.4, 9.8, 14.5].map((h, i) => ({ at: iso(base - h * 3600000), destination: "llm" as const, bytes: 6200 + ((i * 3719) % 9000), redactions: [2, 0, 1, 3, 0, 1, 4][i] })),
    { at: iso(base - 2.2 * 3600000), destination: "github" as const, bytes: 1850, redactions: 0 },
  ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  SEED_POSTMORTEMS.forEach((p, i) =>
    state.postmortems.push({ ...p, id: uid(), created_at: iso(base - (40 + i * 6) * 86400000), markdown: pmMarkdown(p) }),
  );

  // ~14 days of history
  const weights = ["redis-oom", "backend-crashloop", "backend-crashloop", "pg-conn-exhaust", "pg-conn-exhaust", "bad-deploy", "code-bug"];
  const hist: IncidentDetail[] = [];
  for (let d = 13; d >= 0; d--) {
    const n = d === 0 ? 1 : Math.floor(rand(1, 4.2));
    for (let k = 0; k < n; k++) {
      const tpl = getScenario(pick(weights))!;
      const start = base - d * 86400000 - rand(1, 20) * 3600000 - 15 * 60000;
      // MTTR improves over time as the knowledge base grows
      const auto = Math.random() < (d > 9 ? 0.55 : 0.82);
      const mttr = auto ? Math.round(rand(38, 95) + d * 4) : Math.round(rand(240, 1500));
      if (Math.random() < 0.05) hist.push(buildHistorical(tpl, start, { escalated: true }));
      else hist.push(buildHistorical(tpl, start, { mttr, resolvedBy: auto ? "autoops" : "human" }));
    }
  }
  // one ledger incident for variety
  const ledgerInc = buildHistorical(getScenario("pg-conn-exhaust")!, base - 3 * 86400000, { mttr: 74, resolvedBy: "autoops" });
  ledgerInc.project = "ledger";
  ledgerInc.title = "Postgres connections exhausted by invoice export";
  ledgerInc.labels = { ...ledgerInc.labels, project: "ledger" };
  hist.push(ledgerInc);

  // incidents from the built-in detectors and one with a fix PR (bookkeeping labels are hidden in the UI)
  const logBurst = buildHistorical(getScenario("backend-crashloop")!, base - 27 * 3600000, { mttr: 52, resolvedBy: "autoops" });
  Object.assign(logBurst, {
    source: "log_watch",
    alert_name: "LogErrorBurst",
    title: "Error burst in demo-target-api logs (42 error lines in 60 s)",
    severity: "warning",
    summary: "42 error lines in the last 60 s in demo-target-api.",
    labels: { alertname: "LogErrorBurst", project: "demo-target", service: "api", container: "demo-target-api", sample: "ConnectionRefusedError: [Errno 111] Connection refused (redis:6379)" },
  });
  const probeFail = buildHistorical(getScenario("backend-crashloop")!, base - 54 * 3600000, { mttr: 71, resolvedBy: "autoops" });
  Object.assign(probeFail, {
    source: "health_probe",
    alert_name: "HealthProbeFailing",
    title: "demo-target-api health probe failing (3 in a row)",
    severity: "critical",
    summary: "GET http://demo-target-api:8000/health failed 3 times: connection refused.",
    labels: { alertname: "HealthProbeFailing", project: "demo-target", service: "api", url: "http://demo-target-api:8000/health", error: "connection refused" },
  });
  const prInc = buildHistorical(getScenario("code-bug")!, base - 4 * 86400000, { mttr: 5400, resolvedBy: "human" });
  prInc.title = "ZeroDivisionError in /products discount calculation (fix PR #38)";
  prInc.labels = {
    ...prInc.labels,
    pull_request: "https://github.com/Vyom077/autoops/pull/38",
    pr_state: "merged",
    pr_image_id: "sha256:9f2c61ab17d0",
    pr_checked_at: iso(base - 4 * 86400000 + 3600000),
    pr_merge_noted: "true",
    pr_closed_noted: "false",
    chaos_run_id: "run-demo-0042",
  };
  // Fix PRs that are still waiting: one for a service with a deploy method (demo-target/api), one
  // without (demo-target/web), so the "Deploy this fix" button can be tried in both states.
  const awaitingMerge = (scenario: string, project: string, service: string, title: string, pr: number) => {
    const inc = buildHistorical(getScenario(scenario)!, base - 2 * 3600000, { escalated: true });
    inc.title = title;
    inc.project = project;
    inc.service = service;
    inc.actions.forEach((a) => Object.assign(a, { status: "succeeded", result: `opened pull request #${pr}` }));
    inc.labels = { ...inc.labels, pull_request: `https://github.com/Vyom077/autoops/pull/${pr}`, pr_state: "open", pr_checked_at: iso(base - 60000) };
    inc.resolved_at = null;
    inc.resolved_by = null;
    inc.mttr_seconds = null;
    return inc;
  };
  hist.push(
    logBurst,
    probeFail,
    prInc,
    awaitingMerge("code-bug", "demo-target", "api", "ZeroDivisionError in /carts summary (fix PR #44 waiting for review)", 44),
    awaitingMerge("code-bug", "demo-target", "web", "KeyError in /static export (fix PR #45 waiting for review)", 45),
  );

  for (const inc of hist) {
    state.incidents.set(inc.id, inc);
    const t = Date.parse(inc.started_at);
    audit("system", "incident.created", `${inc.project}/${inc.service}`, `${inc.alert_name}: ${inc.title}`, inc.id, t + 1500);
    audit("autoops", "investigation.started", inc.id.slice(0, 8), "Agent graph started", inc.id, t + 2000);
    for (const a of inc.actions) {
      if (a.decided_by === "you") audit("user", a.status === "rejected" ? "action.rejected" : "action.approved", `${a.action} → ${a.target}`, "Approved from dashboard", inc.id, Date.parse(a.decided_at!));
      if (a.executed_at) audit("autoops", "action.executed", `${a.action} → ${a.target}`, a.result ?? "", inc.id, Date.parse(a.executed_at));
    }
    if (inc.resolved_at) audit(inc.resolved_by === "human" ? "user" : "autoops", "incident.resolved", inc.id.slice(0, 8), `MTTR ${inc.mttr_seconds}s`, inc.id, Date.parse(inc.resolved_at));
    if (inc.status === "escalated") audit("autoops", "incident.escalated", inc.id.slice(0, 8), "All actions rejected; escalated to on-call", inc.id, Date.parse(inc.updated_at));
  }
  // postmortems for the last few resolved
  hist
    .filter((i) => i.status === "resolved")
    .slice(-6)
    .forEach((inc) => {
      const tpl = getScenario(state.scenarioOf.get(inc.id)!)!;
      const pm = createPostmortemFor(inc, tpl, Date.parse(inc.updated_at));
      inc.postmortem_id = pm.id;
    });
  audit("user", "settings.updated", "mode", "approval → autonomous", null, base - 2 * 86400000);

  // the one waiting for a human, front and centre
  const waiting = buildHistorical(getScenario("redis-oom")!, base - 6 * 60000, { stopAtApproval: true });
  waiting.source = "alertmanager";
  state.incidents.set(waiting.id, waiting);
  applyEffect(waiting, false);
  audit("system", "incident.created", "demo-target/redis", waiting.title, waiting.id, base - 6 * 60000 + 1500);
  audit("autoops", "approval.requested", "flush_redis_keys → redis", "Policy requires human approval", waiting.id, base - 6 * 60000 + 29000);
}

function createPostmortemFor(inc: IncidentDetail, tpl: ScenarioTemplate, at: number): Postmortem {
  const p = {
    title: inc.title.replace(/ — .*/, ""),
    project: inc.project,
    service: inc.service,
    category: inc.rca?.category ?? tpl.rca.category,
    symptoms: tpl.postmortem.symptoms,
    root_cause: tpl.postmortem.root_cause,
    resolution: tpl.postmortem.resolution,
  };
  const pm: Postmortem = { ...p, id: uid(), incident_id: inc.id, tags: tpl.postmortem.tags, created_at: iso(at), source: "generated", markdown: pmMarkdown(p, { incident: inc }) };
  state.postmortems.unshift(pm);
  return pm;
}

/* ------------------------------------------------------------------ services */

function svc(project: string | null, service: string | null) {
  return state.services.get(project ?? "")?.find((s) => s.service === service);
}

function applyEffect(inc: IncidentDetail, broadcast = true) {
  const tpl = getScenario(state.scenarioOf.get(inc.id) ?? "");
  const s = svc(inc.project, inc.service);
  if (!tpl || !s) return;
  const b = BASE[s.service] ?? { cpu: 2, mem: 64, limit: 512 };
  s.state = tpl.effect.state ?? "running";
  s.health = tpl.effect.health;
  if (tpl.effect.cpu) s.cpu_percent = tpl.effect.cpu;
  if (tpl.effect.memRatio) s.memory_bytes = Math.round(b.limit * MiB * tpl.effect.memRatio);
  if (tpl.effect.state === "restarting") {
    s.restart_count += 4;
    s.uptime_seconds = 12;
  }
  s.open_incidents = openCount(inc.project, inc.service);
  if (broadcast) emit("service.health", s);
}

function clearEffect(inc: IncidentDetail, restarted = false) {
  const s = svc(inc.project, inc.service);
  if (!s) return;
  const b = BASE[s.service] ?? { cpu: 2, mem: 64, limit: 512 };
  s.state = "running";
  s.health = s.health === "none" ? "none" : "healthy";
  s.cpu_percent = b.cpu;
  s.memory_bytes = b.mem * MiB;
  if (restarted) {
    s.restart_count += 1;
    s.uptime_seconds = 5;
  }
  s.open_incidents = openCount(inc.project, inc.service);
  emit("service.health", s);
}

function openCount(project: string | null, service: string | null) {
  let n = 0;
  for (const i of state.incidents.values()) if (i.project === project && i.service === service && !["resolved", "escalated"].includes(i.status)) n++;
  return n;
}

/* ------------------------------------------------------------------ simulation */

function touch(inc: IncidentDetail, status?: IncidentStatus) {
  if (status) inc.status = status;
  inc.updated_at = iso(now());
  emit("incident.updated", toIncident(inc));
}

function upsertStep(inc: IncidentDetail, step: AgentStep) {
  const i = inc.steps.findIndex((s) => s.id === step.id);
  if (i >= 0) inc.steps[i] = step;
  else inc.steps.push(step);
  emit("step.updated", step);
}

async function runStep(inc: IncidentDetail, agent: AgentName, t: StepTemplate, ms: number, alive: () => boolean, patch?: Partial<AgentStep>) {
  if (!alive()) return null;
  const step = makeStep(inc.id, agent, t, "running", now(), null);
  upsertStep(inc, step);
  await sleep(ms * rand(0.85, 1.2));
  if (!alive()) return null;
  const done = { ...makeStep(inc.id, agent, t, "completed", Date.parse(step.started_at!), now()), id: step.id, ...patch };
  upsertStep(inc, done);
  return done;
}

async function investigate(id: string) {
  const inc = state.incidents.get(id);
  if (!inc) return;
  const tpl = getScenario(state.scenarioOf.get(id) ?? "") ?? SCENARIOS.find((s) => s.incident.service === inc.service) ?? SCENARIOS[1];
  state.scenarioOf.set(id, tpl.name);
  const token = (state.runTokens.get(id) ?? 0) + 1;
  state.runTokens.set(id, token);
  const alive = () => state.runTokens.get(id) === token;
  const T = tpl.steps(Date.parse(inc.started_at));

  touch(inc, "investigating");
  audit("autoops", "investigation.started", id.slice(0, 8), "Agent graph started", id);
  await runStep(inc, "triage", T.triage, 1800, alive);
  if (!alive()) return;
  const inv = await Promise.all([
    runStep(inc, "logs", T.logs, 3200, alive),
    runStep(inc, "metrics", T.metrics, 3900, alive),
    runStep(inc, "changes", T.changes, 2300, alive),
    runStep(inc, "knowledge", T.knowledge, 2800, alive).then((st) => {
      inc.similar_postmortems = similarFor(tpl);
      return st;
    }),
  ]);
  if (!alive()) return;
  touch(inc);

  await runStep(inc, "rca", T.rca, 3600, alive);
  if (!alive()) return;
  recordEgress(llmDestination(), Math.round(rand(5200, 15500)), Math.round(rand(0, 4)));
  inc.rca = { ...tpl.rca, evidence_refs: inv.filter((s): s is AgentStep => !!s && s.agent !== "knowledge").map((s) => s.id) };
  emit("rca.ready", { incident_id: id, rca: inc.rca });

  const planner = makeStep(inc.id, "planner", T.planner, "running", now(), null);
  upsertStep(inc, planner);
  await sleep(2200);
  if (!alive()) return;
  inc.actions = makeActions(inc, tpl, now());
  inc.actions.forEach((a) => emit("action.updated", a));
  upsertStep(inc, { ...makeStep(inc.id, "planner", T.planner, "completed", Date.parse(planner.started_at!), now()), id: planner.id });

  const policy = makeStep(inc.id, "policy", T.policy, "running", now(), null);
  upsertStep(inc, policy);
  await sleep(900);
  if (!alive()) return;
  // a test incident (readiness check) runs the agents but never executes anything
  if (state.testIds.has(id)) {
    for (const a of inc.actions) Object.assign(a, { status: "proposed", result: "Test incident: nothing was executed." });
    inc.actions.forEach((a) => emit("action.updated", a));
    upsertStep(inc, { ...policy, status: "completed", finished_at: iso(now()), summary: "Test incident: the plan was checked against the policy, but no action is executed." });
    Object.assign(inc, { resolved_at: iso(now()), resolved_by: "autoops", mttr_seconds: Math.round((now() - Date.parse(inc.started_at)) / 1000) });
    touch(inc, "resolved");
    audit("autoops", "test_incident.completed", `${inc.project}/${inc.service}`, "Test incident finished; nothing was executed", id);
    return;
  }
  const mode = effectiveMode(inc.project);
  if (mode === "observe") {
    for (const a of inc.actions) {
      Object.assign(a, { status: "rejected", result: "observe mode: not executed", decided_by: "autoops", decided_at: iso(now()) });
      emit("action.updated", a);
    }
    upsertStep(inc, { ...policy, status: "completed", finished_at: iso(now()), summary: "Observe mode is on for this project: AutoOps investigates and proposes, but never acts. Nothing was executed." });
    touch(inc, "escalated");
    audit("autoops", "plan_only", `${inc.project}/${inc.service}`, "observe mode", id);
    return;
  }
  let waiting = false;
  for (const a of inc.actions) {
    const auto = a.approval === "auto" && mode === "autonomous" && state.settings.auto_remediation_enabled;
    if (auto) Object.assign(a, { status: "approved", decided_by: "autoops", decided_at: iso(now()) });
    else {
      a.status = "awaiting_approval";
      waiting = true;
    }
    emit("action.updated", a);
  }
  upsertStep(inc, { ...policy, status: "completed", finished_at: iso(now()), summary: policySummary(inc) });
  if (waiting) {
    touch(inc, "awaiting_approval");
    audit("autoops", "approval.requested", inc.actions.map((a) => `${a.action} → ${a.target}`).join(", "), "Policy requires human approval", id);
    return;
  }
  await execute(id, alive);
}

async function execute(id: string, alive: () => boolean) {
  const inc = state.incidents.get(id);
  if (!inc) return;
  const tpl = getScenario(state.scenarioOf.get(id) ?? "")!;
  const T = tpl.steps(Date.parse(inc.started_at));
  touch(inc, "remediating");
  const exec = makeStep(inc.id, "executor", T.executor, "running", now(), null);
  upsertStep(inc, exec);
  for (const a of inc.actions.filter((x) => x.status === "approved")) {
    a.status = "executing";
    emit("action.updated", a);
    await sleep(1800);
    if (!alive()) return;
    Object.assign(a, { status: "succeeded", executed_at: iso(now()), result: tpl.actions.find((x) => x.action === a.action)?.result ?? "ok" });
    emit("action.updated", a);
    audit("autoops", "action.executed", `${a.action} → ${a.target}`, a.result ?? "", id);
  }
  upsertStep(inc, { ...makeStep(inc.id, "executor", T.executor, "completed", Date.parse(exec.started_at!), now()), id: exec.id });
  clearEffect(inc, inc.actions.some((a) => a.action === "restart_container" || a.action === "rollback_image"));

  // A fix pull request fixes nothing until a human merges it: hand over instead of verifying.
  const pr = inc.actions.find((a) => a.action === "open_pull_request" && a.status === "succeeded");
  if (pr) {
    inc.labels = { ...inc.labels, pull_request: "https://github.com/Vyom077/autoops/pull/42", pr_state: "open" };
    inc.steps.push(
      makeStep(
        inc.id,
        "policy",
        {
          title: "Handed to a human: review the fix PR",
          summary: "A fix pull request is open: https://github.com/Vyom077/autoops/pull/42.\nThe bug stays live until a human reviews and merges it, so AutoOps does not mark this incident resolved.",
          evidence: [],
        },
        "completed",
        now(),
        now(),
      ),
    );
    touch(inc, "escalated");
    audit("autoops", "handoff", id.slice(0, 8), "fix PR #42", id);
    return;
  }

  touch(inc, "verifying");
  await runStep(inc, "verifier", T.verifier, 2800, alive);
  if (!alive()) return;
  inc.status = "resolved";
  inc.resolved_at = iso(now());
  inc.mttr_seconds = Math.round((now() - Date.parse(inc.started_at)) / 1000);
  inc.resolved_by = "autoops";
  touch(inc);
  const svcState = svc(inc.project, inc.service);
  if (svcState) {
    svcState.open_incidents = openCount(inc.project, inc.service);
    emit("service.health", svcState);
  }
  audit("autoops", "incident.resolved", id.slice(0, 8), `Verified recovery · MTTR ${inc.mttr_seconds}s`, id);

  await runStep(inc, "postmortem", T.postmortem, 2400, alive);
  if (!alive()) return;
  const pm = createPostmortemFor(inc, tpl, now());
  inc.postmortem_id = pm.id;
  emit("postmortem.created", pm);
  touch(inc);
}

function startIncident(tpl: ScenarioTemplate, source: Incident["source"]) {
  const inc = newIncident(tpl, now() - 20000, source);
  inc.created_at = iso(now());
  inc.updated_at = inc.created_at;
  state.incidents.set(inc.id, inc);
  applyEffect(inc);
  emit("incident.created", toIncident(inc));
  audit("system", "incident.created", `${inc.project}/${inc.service}`, `${inc.alert_name}: ${inc.title}`, inc.id);
  setTimeout(() => void investigate(inc.id), 900);
  return inc;
}

/* ------------------------------------------------------------------ ambient activity */

let ambientStarted = false;
function startAmbient() {
  if (ambientStarted || typeof window === "undefined") return;
  ambientStarted = true;
  seed();
  // a live incident a few seconds after the dashboard opens, so the demo is never static
  setTimeout(() => startIncident(getScenario("backend-crashloop")!, "docker_events"), 5000);
  // jitter container metrics
  setInterval(() => {
    for (const list of state.services.values()) {
      for (const s of list) {
        if (s.state !== "running") continue;
        const b = BASE[s.service] ?? { cpu: 2, mem: 64, limit: 512 };
        const affected = s.health === "unhealthy";
        s.cpu_percent = Math.max(0.1, Math.round((affected ? (s.cpu_percent ?? b.cpu) : b.cpu) * rand(0.8, 1.25) * 10) / 10);
        if (!affected) s.memory_bytes = Math.round(b.mem * MiB * rand(0.96, 1.05));
        s.uptime_seconds = (s.uptime_seconds ?? 0) + 5;
      }
    }
    const all = [...state.services.values()].flat();
    if (!all.length) return; // every project was deleted
    emit("service.health", pick(all));
    emit("service.health", pick(all));
  }, 5000);
  setInterval(() => emit("ping", {}), 15000);
}

/* ------------------------------------------------------------------ queries */

function listIncidents(q: URLSearchParams): Incident[] {
  const status = q.get("status");
  const project = q.get("project");
  const severity = q.get("severity");
  const text = (q.get("q") ?? "").toLowerCase();
  const limit = Number(q.get("limit") ?? 50);
  const offset = Number(q.get("offset") ?? 0);
  return [...state.incidents.values()]
    .filter((i) => (!status || i.status === status) && (!project || i.project === project) && (!severity || i.severity === severity))
    .filter((i) => !text || `${i.title} ${i.alert_name} ${i.service} ${i.summary}`.toLowerCase().includes(text))
    .sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at))
    .slice(offset, offset + limit)
    .map(toIncident);
}

function stats(days: number): Stats {
  const since = now() - days * 86400000;
  const all = [...state.incidents.values()].filter((i) => Date.parse(i.started_at) >= since);
  const resolved = all.filter((i) => i.status === "resolved");
  const mttrs = resolved.map((i) => i.mttr_seconds ?? 0).sort((a, b) => a - b);
  const auto = resolved.filter((i) => i.resolved_by === "autoops");
  const actions = all.flatMap((i) => i.actions);
  const bySev: Record<Severity, number> = { critical: 0, warning: 0, info: 0 };
  const byCat: Record<string, number> = {};
  all.forEach((i) => {
    bySev[i.severity]++;
    if (i.rca) byCat[i.rca.category] = (byCat[i.rca.category] ?? 0) + 1;
  });
  const buckets = days <= 1 ? 24 : days;
  const bucketMs = days <= 1 ? 3600000 : 86400000;
  const startBucket = days <= 1 ? Math.floor(now() / bucketMs) * bucketMs - 23 * bucketMs : new Date(new Date().toISOString().slice(0, 10)).getTime() - (days - 1) * bucketMs;
  const timeseries = Array.from({ length: buckets }, (_, k) => {
    const a = startBucket + k * bucketMs;
    const inB = all.filter((i) => Date.parse(i.started_at) >= a && Date.parse(i.started_at) < a + bucketMs);
    const r = inB.filter((i) => i.status === "resolved");
    return {
      date: iso(a),
      incidents: inB.length,
      resolved: r.length,
      mttr_seconds_avg: r.length ? Math.round(r.reduce((s, i) => s + (i.mttr_seconds ?? 0), 0) / r.length) : null,
    };
  });
  return {
    open_incidents: [...state.incidents.values()].filter((i) => !["resolved", "escalated"].includes(i.status)).length,
    resolved_incidents: resolved.length,
    mttr_seconds_avg: mttrs.length ? Math.round(mttrs.reduce((a, b) => a + b, 0) / mttrs.length) : null,
    mttr_seconds_p50: mttrs.length ? mttrs[Math.floor(mttrs.length / 2)] : null,
    autonomy_rate: resolved.length ? auto.length / resolved.length : 0,
    actions_executed: actions.filter((a) => a.status === "succeeded" || a.status === "failed").length,
    actions_failed: actions.filter((a) => a.status === "failed").length,
    by_severity: bySev,
    by_category: byCat,
    timeseries,
    estimated_minutes_saved: Math.round(auto.reduce((s, i) => s + Math.max(0, 25 - (i.mttr_seconds ?? 0) / 60), 0)),
  };
}

function logsFor(project: string, service: string, tail: number): string[] {
  const s = svc(project, service);
  if (!s) throw new ApiError(404, `Service ${project}/${service} not found`);
  const open = [...state.incidents.values()].find((i) => i.project === project && i.service === service && !["resolved", "escalated"].includes(i.status));
  const tpl = open ? getScenario(state.scenarioOf.get(open.id) ?? "") : undefined;
  const normal: Record<string, string[]> = {
    api: ['INFO  GET /products 200 {ms}ms', 'INFO  GET /health 200 1ms', 'INFO  POST /cart/items 201 {ms}ms', 'INFO  GET /products/{id} 200 {ms}ms', "DEBUG cache hit key=cache:product:{id}"],
    backend: ['INFO  GET /invoices 200 {ms}ms', 'INFO  POST /invoices/{id}/pay 200 {ms}ms', "INFO  GET /healthz 200 1ms"],
    worker: ["INFO  Task invoices.render[{id}] succeeded in 0.{ms}s", "INFO  Task invoices.send[{id}] received"],
    web: ['INFO  172.18.0.1 - "GET / HTTP/1.1" 200 {ms}', 'INFO  172.18.0.1 - "GET /static/app.js HTTP/1.1" 304 0'],
    frontend: ['INFO  172.18.0.1 - "GET / HTTP/1.1" 200 {ms}'],
    postgres: ["LOG   checkpoint complete: wrote {ms} buffers", "LOG   connection authorized: user=shop database=shop", "LOG   disconnection: session time: 0:00:0{ms}"],
    redis: ["INFO  1:M  {ms} changes in 60 seconds. Saving...", "INFO  1:M  Background saving terminated with success"],
    qdrant: ["INFO  actix_web::middleware::logger: POST /collections/products/points/search 200 {ms}ms", "INFO  storage: optimizer finished segment {id}"],
  };
  const pool = normal[service] ?? normal.api;
  const n = Math.min(tail, 400);
  const t = now();
  const lines: string[] = [];
  for (let i = n; i > 0; i--) {
    const at = t - i * 1700;
    let line = pick(pool).replace(/\{ms\}/g, String(Math.floor(rand(2, 95)))).replace(/\{id\}/g, String(Math.floor(rand(1000, 9999))));
    if (tpl && i < 40 && Math.random() < 0.35) {
      const ev = tpl.steps(t).logs.evidence.find((e) => e.kind === "log");
      const errs = ev?.content.split("\n").map((l) => l.slice(25)) ?? [];
      if (errs.length) line = pick(errs);
    }
    lines.push(`${new Date(at).toISOString()} ${line}`);
  }
  return lines;
}

function searchPostmortems(query: string, limit: number) {
  const terms = query.toLowerCase().split(/[^a-z0-9]+/).filter((w) => w.length > 2);
  return state.postmortems
    .map((p) => {
      const hay = `${p.title} ${p.symptoms} ${p.root_cause} ${p.resolution} ${p.tags.join(" ")} ${p.service}`.toLowerCase();
      const hits = terms.filter((t) => hay.includes(t)).length;
      const score = terms.length ? 0.35 + 0.6 * (hits / terms.length) - Math.random() * 0.02 : 0;
      return { postmortem_id: p.id, title: p.title, score: Math.round(score * 1000) / 1000 };
    })
    .filter((m) => m.score > 0.4)
    .sort((a, b) => b.score - a.score)
    .slice(0, limit);
}

/** The multi-provider view of the LLM settings, derived like the real API does. */
function llmView(): Settings["llm"] {
  const l = state.settings.llm;
  const keys = hostedKeys();
  const sources = state.keySource;
  const providers = Object.fromEntries(
    PROVIDER_ORDER.map((p) => [
      p,
      {
        id: p,
        label: PROVIDER_META[p].label,
        host: PROVIDER_META[p].host,
        key_url: PROVIDER_META[p].keyUrl,
        embeddings: PROVIDER_META[p].embeddings,
        api_key_set: keys[p],
        api_key_source: keys[p] ? sources[p] : "none",
        base_url: p === "openai" ? l.base_url : state.baseUrls[p],
      } satisfies ProviderSetting,
    ]),
  ) as Record<ProviderId, ProviderSetting>;
  const hosted = llmEffective() === "openai";
  const roles = Object.fromEntries(
    ROLES.map((r) => {
      const cfg = l.roles![r];
      const eff = answering(r);
      return [
        r,
        {
          provider: cfg.provider,
          model: cfg.model,
          help: ROLE_INFO[r].text,
          effective_provider: eff,
          effective_model: eff ? roleModel(r, cfg, eff) : null,
          fallback: hosted && !!eff && eff !== cfg.provider,
          warning: hosted ? roleWarning(cfg.provider, keys, eff) : null,
        },
      ];
    }),
  ) as Settings["llm"]["roles"];
  const embedEff = hosted ? routeEmbed(l.embed!.provider, keys) : null;
  const embed = {
    provider: l.embed!.provider,
    model: l.embed!.model,
    effective_provider: embedEff,
    effective_model: embedEff ? (embedEff === l.embed!.provider ? l.embed!.model : PRESETS[embedEff].embed) : null,
    note: llmEffective() === "off" ? "Rule-based mode: postmortem search uses local hashing." : hosted ? embedNote(l.embed!.provider, keys, embedEff) : "Your local server (falls back to local hashing).",
  };
  return { ...l, api_key_set: keys.openai, api_key_source: keys.openai ? sources.openai : "none", providers, roles, embed };
}

/** Models a key can use (what the provider's models endpoint would list). */
function providerModels(p: ProviderId): string[] {
  if (p === "anthropic") return ["claude-fable-5-1", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"];
  if (p === "gemini") return ["gemini-3.1-pro-preview", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-embedding-2", "gemini-embedding-001"];
  return ["gpt-6-luna", "gpt-6-sol", "gpt-5.2", "gpt-5.2-mini", "o5-mini", "text-embedding-3-small", "text-embedding-3-large"];
}

function publicSettings(): Settings {
  return clone({ ...state.settings, llm: llmView() });
}

function updateSettings(body: SettingsUpdate): Settings {
  const prevMode = state.settings.mode;
  const prevLlm = state.settings.llm.mode;
  const { api_key: legacyKey, providers: provIn, roles: rolesIn, embed: embedIn, ...llm } = body.llm;
  const api_key = legacyKey ?? provIn?.openai?.api_key;
  const { slack_webhook, github_token, gitlab_token, ...integrations } = body.integrations;
  if (api_key !== undefined) {
    state.secrets.api_key = api_key || null;
    state.keySource.openai = api_key ? "dashboard" : "none";
  }
  for (const p of ["anthropic", "gemini"] as const) {
    const k = provIn?.[p]?.api_key;
    if (k !== undefined) {
      state.secrets[`${p}_api_key`] = k || null;
      state.keySource[p] = k ? "dashboard" : "none";
    }
    if (provIn?.[p] && "base_url" in provIn[p]!) state.baseUrls[p] = provIn[p]!.base_url?.trim() || null;
  }
  if (slack_webhook !== undefined) state.secrets.slack_webhook = slack_webhook || null;
  if (github_token !== undefined) state.secrets.github_token = github_token || null;
  if (gitlab_token !== undefined) state.secrets.gitlab_token = gitlab_token || null;
  state.settings = {
    ...state.settings,
    ...body,
    llm: { ...state.settings.llm, ...llm, api_key_set: !!state.secrets.api_key, api_key_source: api_key !== undefined ? (api_key ? "dashboard" : "none") : state.settings.llm.api_key_source, providers: undefined, roles: state.settings.llm.roles, embed: state.settings.llm.embed },
    integrations: {
      ...state.settings.integrations,
      ...integrations,
      slack_webhook_set: !!state.secrets.slack_webhook,
      github_token_set: !!state.secrets.github_token,
      github_token_source: github_token !== undefined ? (github_token ? "dashboard" : "none") : state.settings.integrations.github_token_source,
      gitlab_token_set: !!state.secrets.gitlab_token,
      gitlab_token_source: gitlab_token !== undefined ? (gitlab_token ? "dashboard" : "none") : state.settings.integrations.gitlab_token_source,
    },
  };
  state.settings.llm.base_url = state.settings.llm.base_url?.trim() || null;
  // roles: a role's provider (and model) from `roles`, or the flat model_* fields; a new provider without a model gets its preset
  const roles = state.settings.llm.roles!;
  for (const r of ROLES) {
    const inc = rolesIn?.[r];
    if (inc?.provider) {
      roles[r] = { provider: inc.provider, model: inc.model || PRESETS[inc.provider][r] };
    } else if (inc?.model) roles[r] = { ...roles[r], model: inc.model };
    const flat = (llm as Record<string, unknown>)[`model_${r}`];
    if (typeof flat === "string" && flat && !inc?.model && !inc?.provider) roles[r] = { ...roles[r], model: flat };
    (state.settings.llm as unknown as Record<string, unknown>)[`model_${r}`] = roles[r].model;
  }
  if (embedIn?.provider) state.settings.llm.embed = { provider: embedIn.provider, model: embedIn.model || PRESETS[embedIn.provider].embed || state.settings.llm.embed!.model };
  else if (embedIn?.model) state.settings.llm.embed = { ...state.settings.llm.embed!, model: embedIn.model };
  else if (llm.embed_model && llm.embed_model !== state.settings.llm.embed!.model) state.settings.llm.embed = { ...state.settings.llm.embed!, model: llm.embed_model };
  state.settings.llm.embed_model = state.settings.llm.embed!.model;
  if (prevLlm !== state.settings.llm.mode) audit("user", "settings.updated", "llm.mode", `${prevLlm} → ${state.settings.llm.mode}`);
  if (prevMode !== state.settings.mode) audit("user", "settings.updated", "mode", `${prevMode} → ${state.settings.mode}`);
  else audit("user", "settings.updated", "settings", "Settings saved from dashboard");
  return publicSettings();
}

/* ------------------------------------------------------------------ router */

type Handler = (m: RegExpMatchArray, q: URLSearchParams, body: unknown) => unknown;
const routes: [string, RegExp, Handler][] = [];
const on = (method: string, pattern: string, h: Handler) =>
  routes.push([method, new RegExp("^" + pattern.replace(/\{(\w+)\}/g, "([^/]+)") + "$"), h]);

function getInc(id: string) {
  const inc = state.incidents.get(id);
  if (!inc) throw new ApiError(404, "Incident not found");
  return inc;
}
/** Repository token is write-only: undefined keeps the stored one, "" clears it; it is never returned. */
function cleanRepo(repo: ProjectProfile["repository"], prev: ProjectProfile["repository"]): ProjectProfile["repository"] {
  if (!repo) return null;
  const { token, ...rest } = repo;
  const token_set = token === undefined ? !!prev?.token_set : token !== "";
  return { ...rest, token_set };
}
/** Deploy webhook tokens are write-only too: undefined keeps the stored flag, "" clears it, never returned. */
function cleanDeploys(p: ProjectProfile, prev: ProjectProfile | null) {
  for (const [name, spec] of Object.entries(p.services)) {
    if (!spec.deploy) continue;
    const { webhook_token, ...rest } = spec.deploy;
    const was = !!prev?.services[name]?.deploy?.webhook_token_set;
    spec.deploy = { ...rest, webhook_token_set: webhook_token === undefined ? was : webhook_token !== "" };
  }
}
function getProject(name: string) {
  const p = state.projects.find((x) => x.project === name);
  if (!p) throw new ApiError(404, `Project ${name} not found`);
  return p;
}

on("GET", "/health", () =>
  authEnabled() && !sessionActive()
    ? { status: "ok", version: "0.2.0-demo", auth_required: true }
    : {
        status: "ok",
        version: "0.2.0-demo",
        auth_required: authEnabled(),
        docker: true,
        llm: llmEffective() === "off" ? "offline" : llmEffective() === "local" ? "local" : (answering("fast") ?? "offline"),
        llm_providers: llmEffective() === "off" ? [] : PROVIDER_ORDER.filter((p) => ROLES.some((r) => answering(r) === p)),
        qdrant: true,
        prometheus: false,
        lite: true,
        llm_mode: llmEffective(),
      },
);

on("GET", "/auth/me", () => ({ authenticated: !authEnabled() || sessionActive(), auth_enabled: authEnabled() }));
on("POST", "/auth/login", (_m, _q, b) => {
  const t = now();
  if (state.auth.lockedUntil > t) throw new ApiError(429, "too many login attempts", Math.ceil((state.auth.lockedUntil - t) / 1000));
  if ((b as { password?: string })?.password === DEMO_PASSWORD) {
    state.auth.failures = 0;
    setSession(true);
    return { ok: true, expires_at: iso(t + 12 * 3600000) };
  }
  state.auth.failures += 1;
  if (state.auth.failures >= 5) {
    state.auth.failures = 0;
    state.auth.lockedUntil = t + 20000;
    throw new ApiError(429, "too many login attempts", 20);
  }
  throw new ApiError(401, "invalid password");
});
on("POST", "/auth/logout", () => {
  setSession(false);
  return { ok: true };
});
on("GET", "/incidents", (_m, q) => listIncidents(q));
on("POST", "/incidents/manual", (_m, _q, b) => {
  const body = b as { title: string; project: string; service: string; severity: Severity; description: string };
  if (!body?.title) throw new ApiError(422, "title is required");
  const tpl = SCENARIOS.find((s) => s.incident.service === body.service) ?? SCENARIOS[1];
  const inc = newIncident(tpl, now(), "manual");
  Object.assign(inc, {
    title: body.title,
    alert_name: "ManualIncident",
    project: body.project || null,
    service: body.service || null,
    severity: body.severity,
    summary: body.description.split("\n")[0] ?? "",
    description: body.description,
    labels: { project: body.project, service: body.service },
    alert_count: 1,
    created_at: iso(now()),
    updated_at: iso(now()),
  });
  state.incidents.set(inc.id, inc);
  emit("incident.created", toIncident(inc));
  audit("user", "incident.created", `${inc.project}/${inc.service}`, `Manual: ${inc.title}`, inc.id);
  return toIncident(inc);
});
on("GET", "/incidents/{id}", (m) => getInc(m[1]));
on("POST", "/incidents/{id}/investigate", (m) => {
  const inc = getInc(m[1]);
  inc.steps = [];
  inc.rca = null;
  inc.actions = [];
  inc.similar_postmortems = [];
  Object.assign(inc, { resolved_at: null, mttr_seconds: null, resolved_by: null });
  if (!state.scenarioOf.has(inc.id)) state.scenarioOf.set(inc.id, (SCENARIOS.find((s) => s.incident.service === inc.service) ?? SCENARIOS[1]).name);
  applyEffect(inc);
  touch(inc, "investigating");
  void investigate(inc.id);
  return inc;
});
on("POST", "/incidents/{id}/check-pr", (m) => {
  const inc = getInc(m[1]);
  const url = inc.labels?.pull_request;
  if (!url) return { pr_state: "unknown", resolved: false, detail: "this incident has no fix pull request" };
  // demo: first check finds it merged, still waiting for a deploy; the next one sees recovery
  if (inc.labels.pr_state !== "merged") {
    inc.labels = { ...inc.labels, pr_state: "merged", pr_merged_at: iso(now()), pr_merged_by: "vyom", pr_merge_sha: "9fd3a1c47be2d86e0b5f1a3c7d9e2f4a6b8c0d1e", pr_checked_at: iso(now()) };
    touch(inc, inc.status);
    return { pr_state: "merged", resolved: false, detail: "merged, waiting for the fix to be deployed" };
  }
  Object.assign(inc, { resolved_by: "autoops" });
  touch(inc, "resolved");
  return { pr_state: "merged", resolved: true, detail: "merged, deployed and verified: resolved" };
});
registerDeployMock({
  on: (method, pattern, h) => on(method, pattern, h as Handler),
  emit,
  getInc,
  project: (name) => state.projects.find((x) => x.project === name),
  mode: (project) => effectiveMode(project),
  resolveIncident: (inc) => {
    Object.assign(inc, { resolved_by: "autoops", resolved_at: iso(now()), mttr_seconds: Math.round((now() - Date.parse(inc.started_at)) / 1000) });
    touch(inc, "resolved");
    clearEffect(inc, true);
  },
  audit: (actor, action, target, detail, incident_id = null) => audit(actor, action, target, detail, incident_id),
});
on("POST", "/incidents/{id}/resolve", (m, _q, b) => {
  const inc = getInc(m[1]);
  state.runTokens.set(inc.id, (state.runTokens.get(inc.id) ?? 0) + 1);
  Object.assign(inc, { resolved_at: iso(now()), resolved_by: "human", mttr_seconds: Math.round((now() - Date.parse(inc.started_at)) / 1000) });
  inc.steps.filter((s) => s.status === "running").forEach((s) => upsertStep(inc, { ...s, status: "skipped", finished_at: iso(now()) }));
  touch(inc, "resolved");
  clearEffect(inc);
  audit("user", "incident.resolved", inc.id.slice(0, 8), (b as { note?: string })?.note || "Resolved manually", inc.id);
  return toIncident(inc);
});
on("POST", "/incidents/{id}/escalate", (m, _q, b) => {
  const inc = getInc(m[1]);
  state.runTokens.set(inc.id, (state.runTokens.get(inc.id) ?? 0) + 1);
  touch(inc, "escalated");
  audit("user", "incident.escalated", inc.id.slice(0, 8), (b as { note?: string })?.note || "Escalated to on-call", inc.id);
  return toIncident(inc);
});
on("POST", "/incidents/{id}/actions/{aid}/(approve|reject)", (m, _q, b) => {
  const inc = getInc(m[1]);
  const a = inc.actions.find((x) => x.id === m[2]);
  if (!a) throw new ApiError(404, "Action not found");
  if (a.status !== "awaiting_approval" && a.status !== "proposed") throw new ApiError(409, `Action is ${a.status}`);
  const approve = m[3] === "approve";
  Object.assign(a, { status: approve ? "approved" : "rejected", decided_by: "you", decided_at: iso(now()) });
  emit("action.updated", a);
  audit("user", approve ? "action.approved" : "action.rejected", `${a.action} → ${a.target}`, (b as { note?: string })?.note || (approve ? "Approved from dashboard" : "Rejected from dashboard"), inc.id);
  if (!inc.actions.some((x) => x.status === "awaiting_approval")) {
    if (inc.actions.some((x) => x.status === "approved")) {
      const token = (state.runTokens.get(inc.id) ?? 0) + 1;
      state.runTokens.set(inc.id, token);
      setTimeout(() => void execute(inc.id, () => state.runTokens.get(inc.id) === token), 400);
    } else {
      touch(inc, "escalated");
      audit("autoops", "incident.escalated", inc.id.slice(0, 8), "All actions rejected; escalated to on-call", inc.id);
    }
  }
  return a;
});

on("GET", "/catalog/actions", () => CATALOG);

on("GET", "/projects", () => state.projects);
on("POST", "/projects", (_m, _q, b) => {
  const p = b as ProjectProfile;
  if (!p?.project) throw new ApiError(422, "project is required");
  if (state.projects.some((x) => x.project === p.project)) throw new ApiError(409, `Project ${p.project} already exists`);
  p.repository = cleanRepo(p.repository, null);
  cleanDeploys(p, null);
  state.projects.push(p);
  if (!state.services.has(p.project)) {
    state.services.set(
      p.project,
      Object.entries(p.services).map(([name, spec]) => ({
        project: p.project, service: name, container: spec.container, state: "running", health: spec.health ? "healthy" : "none",
        cpu_percent: rand(0.5, 6), memory_bytes: rand(30, 300) * MiB, memory_limit_bytes: 1024 * MiB, restart_count: 0,
        image: `${spec.container}:latest`, uptime_seconds: Math.round(rand(1, 30) * 3600), open_incidents: 0,
      })),
    );
  }
  audit("user", "project.created", p.project, `${Object.keys(p.services).length} services`);
  return p;
});
on("GET", "/projects/{p}", (m) => getProject(decodeURIComponent(m[1])));
on("PUT", "/projects/{p}", (m, _q, b) => {
  const name = decodeURIComponent(m[1]);
  getProject(name);
  const p = b as ProjectProfile;
  p.repository = cleanRepo(p.repository, getProject(name).repository);
  cleanDeploys(p, getProject(name));
  state.projects = state.projects.map((x) => (x.project === name ? p : x));
  audit("user", "project.updated", name, "Profile saved from dashboard");
  return p;
});
on("DELETE", "/projects/{p}", (m) => {
  const name = decodeURIComponent(m[1]);
  getProject(name);
  state.projects = state.projects.filter((x) => x.project !== name);
  state.services.delete(name);
  audit("user", "project.deleted", name, "Deleted from dashboard");
  return undefined;
});
on("GET", "/projects/{p}/services", (m) => {
  const name = decodeURIComponent(m[1]);
  getProject(name);
  return state.services.get(name) ?? [];
});
on("GET", "/projects/{p}/services/{s}/logs", (m, q) => ({ lines: logsFor(decodeURIComponent(m[1]), decodeURIComponent(m[2]), Number(q.get("tail") ?? 200)) }));
on("GET", "/docker/compose-projects", () => [
  { name: "demo-target", containers: 5 },
  { name: "ledger", containers: 5 },
  { name: "autoops", containers: 7 },
  { name: "blog", containers: 3 },
]);
on("POST", "/projects/discover", (_m, _q, b) => {
  const name = (b as { compose_project: string })?.compose_project;
  if (!name) throw new ApiError(422, "compose_project is required");
  const existing = state.projects.find((p) => p.compose_project === name);
  if (existing) return { ...clone(existing), project: `${name}-copy` };
  const services: ProjectProfile["services"] =
    name === "blog"
      ? {
          ghost: { container: "blog-ghost", type: "app", health: "http://blog-ghost:2368/ghost/api/admin/site/", critical: true },
          mysql: { container: "blog-mysql", type: "mysql", health: null, critical: true },
          caddy: { container: "blog-caddy", type: "proxy", health: null, critical: false },
        }
      : { app: { container: `${name}-app-1`, type: "app", health: null, critical: true } };
  return {
    project: name,
    compose_project: name,
    description: `Discovered from Docker Compose project "${name}".`,
    services,
    telemetry: { prometheus: "http://prometheus:9090", logs: "docker" },
    remediation: [{ action: "restart_container", targets: Object.keys(services).filter((s) => services[s].type !== "mysql"), approval: "human" }],
    repository: null,
    enabled: true,
    mode_override: null,
  } satisfies ProjectProfile;
});

on("GET", "/projects/{p}/network", (m) => networkInfo(networksOf(getProject(decodeURIComponent(m[1])))));
on("POST", "/projects/{p}/network/join", (m) => {
  const p = getProject(decodeURIComponent(m[1]));
  networksOf(p).forEach((n) => (n.joined = true));
  audit("user", "network.joined", p.project, `AutoOps connected to ${networksOf(p).map((n) => n.name).join(", ")}`);
  return networkInfo(networksOf(p));
});
on("POST", "/projects/{p}/network/leave", (m) => {
  const p = getProject(decodeURIComponent(m[1]));
  networksOf(p).forEach((n) => (n.joined = false));
  audit("user", "network.left", p.project, "AutoOps disconnected");
  return networkInfo(networksOf(p));
});
on("GET", "/projects/{p}/readiness", (m) => {
  const p = getProject(decodeURIComponent(m[1]));
  return computeReadiness({
    profile: p,
    services: state.services.get(p.project) ?? [],
    nets: networksOf(p),
    llmEffective: llmEffective(),
    llmKeySet: Object.values(hostedKeys()).some(Boolean),
    llmProviders: PROVIDER_ORDER.filter((p) => ROLES.some((r) => answering(r) === p)).map((p) => PROVIDER_META[p].short),
    llmMode: state.settings.llm.mode,
    githubTokenSet: !!state.secrets.github_token,
    gitlabTokenSet: !!state.secrets.gitlab_token,
  });
});
on("POST", "/projects/{p}/readiness/test-incident", (m) => {
  const p = getProject(decodeURIComponent(m[1]));
  const tpl = getScenario("backend-crashloop")!;
  const service = Object.entries(p.services).find(([, s]) => s.type === "app")?.[0] ?? Object.keys(p.services)[0] ?? "app";
  const inc = newIncident(tpl, now() - 3000, "manual");
  Object.assign(inc, {
    title: `Test incident for ${p.project}`,
    alert_name: "AutoOpsTestIncident",
    project: p.project,
    service,
    severity: "info",
    summary: "A harmless test incident sent from the readiness checklist.",
    description: "Sent by you to check that detection, the agents and the policy work for this project. No action is executed.",
    labels: { alertname: "AutoOpsTestIncident", project: p.project, service, severity: "info", test: "true" },
    alert_count: 1,
    created_at: iso(now()),
    updated_at: iso(now()),
  });
  state.testIds.add(inc.id);
  state.incidents.set(inc.id, inc);
  emit("incident.created", toIncident(inc));
  audit("user", "test_incident.created", `${p.project}/${service}`, "Test incident sent from the readiness checklist", inc.id);
  setTimeout(() => void investigate(inc.id), 700);
  return toIncident(inc);
});

on("GET", "/egress", () => egressView());
on("POST", "/egress/redact-preview", (_m, _q, b) => {
  const text = (b as { text?: string })?.text ?? "";
  if (typeof text !== "string") throw new ApiError(422, "text is required");
  return redactPreview(text);
});

on("GET", "/settings", () => publicSettings());
on("PUT", "/settings", (_m, _q, b) => updateSettings(b as SettingsUpdate));
on("POST", "/settings/test-llm", (_m, _q, b) => {
  const body = (b ?? {}) as { provider?: ProviderId; role?: LlmRole };
  const mode = llmEffective();
  const roles = state.settings.llm.roles!;
  if (!body.provider) {
    // the original behaviour: the provider behind the fast role
    if (mode === "off") return { ok: true, model: "rule-based", latency_ms: 0 };
    if (mode === "local") return { ok: true, model: "local-model", latency_ms: Math.round(rand(60, 240)) };
    const p = answering("fast");
    return p
      ? { ok: true, provider: p, model: roleModel("fast", roles.fast, p), latency_ms: Math.round(rand(380, 920)) }
      : { ok: false, model: roles.fast.model, latency_ms: 0, error: "no API key configured" };
  }
  const p = body.provider;
  const role = body.role ?? "fast";
  const label = PROVIDER_META[p].label;
  const model = roleModel(role, roles[role], p);
  if (mode === "off") return { ok: false, provider: p, model, latency_ms: 0, error: "LLM mode is off: no model is called. Set the mode to auto or hosted to test." };
  if (mode === "local" && p !== "openai") return { ok: false, provider: p, model, latency_ms: 0, error: `LLM mode is local: ${label} (hosted) is never called.` };
  if (!hostedKeys()[p]) return { ok: false, provider: p, model, latency_ms: 0, error: `no ${label} API key configured` };
  if (/bad|wrong|invalid/i.test(String(state.secrets[`${p === "openai" ? "api" : p}_api_key` as keyof Secrets] ?? ""))) {
    return { ok: false, provider: p, model, latency_ms: 90, error: `401: the ${label} API key was rejected (wrong, revoked or from another account); re-enter it in Settings → LLM` };
  }
  return { ok: true, provider: p, model, latency_ms: Math.round(rand(300, 900)), models: providerModels(p) };
});
on("GET", "/settings/models", (_m, q) => {
  const p = (q.get("provider") ?? "openai") as ProviderId;
  return hostedKeys()[p] && llmEffective() !== "off" ? providerModels(p).map((id) => ({ id })) : [];
});
on("GET", "/settings/llm-presets", () => ({
  providers: Object.fromEntries(
    PROVIDER_ORDER.map((p) => [p, { label: PROVIDER_META[p].label, host: PROVIDER_META[p].host, key_url: PROVIDER_META[p].keyUrl, embeddings: PROVIDER_META[p].embeddings, defaults: PRESETS[p], models: SUGGESTED_MODELS[p], embed_models: SUGGESTED_EMBED[p] }]),
  ),
  roles: Object.fromEntries(ROLES.map((r) => [r, ROLE_INFO[r].text])),
}));

on("GET", "/postmortems", (_m, q) => {
  const text = (q.get("q") ?? "").toLowerCase();
  const project = q.get("project");
  return state.postmortems
    .filter((p) => (!project || p.project === project) && (!text || `${p.title} ${p.symptoms} ${p.root_cause} ${p.tags.join(" ")}`.toLowerCase().includes(text)))
    .slice(0, Number(q.get("limit") ?? 100));
});
on("POST", "/postmortems/search", (_m, _q, b) => {
  const { query, limit } = b as { query: string; limit?: number };
  return searchPostmortems(query ?? "", limit ?? 10);
});
on("GET", "/postmortems/{id}", (m) => {
  const p = state.postmortems.find((x) => x.id === m[1]);
  if (!p) throw new ApiError(404, "Postmortem not found");
  return p;
});
on("POST", "/postmortems", (_m, _q, b) => {
  const body = b as PostmortemCreate;
  if (!body?.title) throw new ApiError(422, "title is required");
  const pm: Postmortem = {
    id: uid(),
    title: body.title,
    project: body.project || null,
    service: body.service || null,
    incident_id: null,
    category: body.category,
    symptoms: body.symptoms,
    root_cause: body.root_cause,
    resolution: body.resolution,
    tags: body.tags ?? [],
    created_at: iso(now()),
    source: "manual",
    markdown: "",
  };
  pm.markdown = body.markdown?.trim() ? body.markdown : pmMarkdown(pm);
  state.postmortems.unshift(pm);
  emit("postmortem.created", pm);
  audit("user", "postmortem.created", pm.title, "Added to knowledge base");
  return pm;
});
on("DELETE", "/postmortems/{id}", (m) => {
  state.postmortems = state.postmortems.filter((p) => p.id !== m[1]);
  audit("user", "postmortem.deleted", m[1].slice(0, 8), "Removed from knowledge base");
  return undefined;
});

on("GET", "/stats", (_m, q) => stats(Number(q.get("days") ?? 7)));
on("GET", "/audit", (_m, q) => {
  const inc = q.get("incident_id");
  return state.audit.filter((a) => !inc || a.incident_id === inc).slice(0, Number(q.get("limit") ?? 100));
});

on("GET", "/chaos/scenarios", (): ChaosScenario[] =>
  SCENARIOS.map(({ name, title, description, project, expected_alerts, expected_fix }) => ({ name, title, description, project, expected_alerts, expected_fix })),
);
on("POST", "/chaos/scenarios/{name}/run", (m) => {
  const tpl = getScenario(m[1]);
  if (!tpl) throw new ApiError(404, "Scenario not found");
  const run_id = uid();
  audit("user", "chaos.run", tpl.name, `Injected ${tpl.title}`);
  setTimeout(() => startIncident(tpl, "chaos"), 2500);
  return { run_id, started_at: iso(now()) };
});
on("POST", "/chaos/scenarios/{name}/recover", (m) => {
  const tpl = getScenario(m[1]);
  if (!tpl) throw new ApiError(404, "Scenario not found");
  const s = svc(tpl.project, tpl.incident.service);
  if (s) {
    const b = BASE[s.service] ?? { cpu: 2, mem: 64, limit: 512 };
    Object.assign(s, { state: "running", health: "healthy", cpu_percent: b.cpu, memory_bytes: b.mem * MiB });
    emit("service.health", s);
  }
  audit("user", "chaos.recover", tpl.name, "Recovery steps executed");
  return { ok: true };
});

export async function mockRequest<T>(method: string, path: string, body?: unknown): Promise<T> {
  seed();
  await sleep(rand(120, 320));
  const url = new URL(path, "http://mock.local");
  // like the real API: everything but /health and /auth/* needs the session
  if (url.pathname !== "/health" && !url.pathname.startsWith("/auth/") && authEnabled() && !sessionActive()) throw new ApiError(401, "not authenticated");
  for (const [m, re, h] of routes) {
    if (m !== method) continue;
    const match = url.pathname.match(re);
    if (match) return clone(h(match, url.searchParams, body)) as T;
  }
  throw new ApiError(404, `Mock: no route for ${method} ${url.pathname}`);
}
