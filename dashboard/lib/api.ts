/**
 * Typed AutoOps API client (docs/API.md). Every call goes through `request`, which routes to
 * the real backend or to the in-browser mock depending on the resolved data source.
 */
import { getConfig } from "./config";
import { resolveSource } from "./datasource";
import { notifyUnauthorized } from "./auth-events";
import type {
  AuthMe,
  Egress,
  LoginResult,
  NetworkInfo,
  Readiness,
  RedactPreview,
  ActionCatalogEntry,
  AuditEntry,
  ChaosScenario,
  ComposeProject,
  Health,
  Incident,
  IncidentDetail,
  IncidentFilters,
  LlmPresets,
  LlmRole,
  LlmTestResult,
  ManualIncident,
  Postmortem,
  PostmortemCreate,
  PostmortemMatch,
  ProjectProfile,
  ProviderId,
  RemediationAction,
  ServiceStatus,
  Settings,
  SettingsUpdate,
  Stats,
  PrCheck,
  Deployment,
  DeployPlan,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    /** Seconds from a `Retry-After` header (429 responses). */
    public retryAfter?: number,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

type Method = "GET" | "POST" | "PUT" | "DELETE";

export async function request<T>(method: Method, path: string, body?: unknown): Promise<T> {
  const source = await resolveSource();
  if (source === "mock") {
    const { mockRequest } = await import("./mock/server");
    try {
      return await mockRequest<T>(method, path, body);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401 && !path.startsWith("/auth/")) notifyUnauthorized();
      throw e;
    }
  }
  const res = await fetch(`${getConfig().apiUrl}${path}`, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    cache: "no-store",
    credentials: "include",
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j?.detail) detail = typeof j.detail === "string" ? j.detail : (j.detail.message ?? JSON.stringify(j.detail));
    } catch {
      /* not json */
    }
    if (res.status === 401 && !path.startsWith("/auth/")) notifyUnauthorized();
    const ra = Number(res.headers.get("Retry-After"));
    throw new ApiError(res.status, detail, Number.isFinite(ra) && ra > 0 ? ra : undefined);
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

function qs(params: Record<string, string | number | undefined | null>) {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : "";
}

const enc = encodeURIComponent;

export const api = {
  health: () => request<Health>("GET", "/health"),

  // auth
  me: () => request<AuthMe>("GET", "/auth/me"),
  login: (password: string) => request<LoginResult>("POST", "/auth/login", { password }),
  logout: () => request<{ ok: boolean }>("POST", "/auth/logout"),

  // incidents
  incidents: (f: IncidentFilters = {}) =>
    request<Incident[]>("GET", `/incidents${qs({ limit: 100, ...f } as Record<string, string | number | undefined>)}`),
  incident: (id: string) => request<IncidentDetail>("GET", `/incidents/${enc(id)}`),
  investigate: (id: string) => request<IncidentDetail>("POST", `/incidents/${enc(id)}/investigate`),
  resolve: (id: string, note?: string) => request<Incident>("POST", `/incidents/${enc(id)}/resolve`, { note }),
  checkPr: (id: string, deployed = false) => request<PrCheck>("POST", `/incidents/${enc(id)}/check-pr`, { deployed }),
  deployPlan: (id: string) => request<DeployPlan>("GET", `/incidents/${enc(id)}/deploy-plan`),
  deploy: (id: string) => request<Deployment>("POST", `/incidents/${enc(id)}/deploy`),
  deployments: (f: { incident_id?: string; project?: string } = {}) => request<Deployment[]>("GET", `/deployments${qs(f)}`),
  deployment: (id: string) => request<Deployment>("GET", `/deployments/${enc(id)}`),
  rollbackDeployment: (id: string) => request<Deployment>("POST", `/deployments/${enc(id)}/rollback`),
  cancelDeployment: (id: string) => request<Deployment>("POST", `/deployments/${enc(id)}/cancel`),
  escalate: (id: string, note?: string) => request<Incident>("POST", `/incidents/${enc(id)}/escalate`, { note }),
  approve: (id: string, actionId: string, note?: string) =>
    request<RemediationAction>("POST", `/incidents/${enc(id)}/actions/${enc(actionId)}/approve`, { note }),
  reject: (id: string, actionId: string, note?: string) =>
    request<RemediationAction>("POST", `/incidents/${enc(id)}/actions/${enc(actionId)}/reject`, { note }),
  createIncident: (body: ManualIncident) => request<Incident>("POST", "/incidents/manual", body),

  // catalog
  catalog: () => request<ActionCatalogEntry[]>("GET", "/catalog/actions"),

  // projects
  projects: () => request<ProjectProfile[]>("GET", "/projects"),
  project: (p: string) => request<ProjectProfile>("GET", `/projects/${enc(p)}`),
  createProject: (body: ProjectProfile) => request<ProjectProfile>("POST", "/projects", body),
  updateProject: (p: string, body: ProjectProfile) => request<ProjectProfile>("PUT", `/projects/${enc(p)}`, body),
  deleteProject: (p: string) => request<void>("DELETE", `/projects/${enc(p)}`),
  services: (p: string) => request<ServiceStatus[]>("GET", `/projects/${enc(p)}/services`),
  serviceLogs: (p: string, s: string, tail = 200) =>
    request<{ lines: string[] }>("GET", `/projects/${enc(p)}/services/${enc(s)}/logs${qs({ tail })}`),
  discover: (compose_project: string) => request<ProjectProfile>("POST", "/projects/discover", { compose_project }),
  composeProjects: () => request<ComposeProject[]>("GET", "/docker/compose-projects"),
  network: (p: string) => request<NetworkInfo>("GET", `/projects/${enc(p)}/network`),
  joinNetwork: (p: string) => request<NetworkInfo>("POST", `/projects/${enc(p)}/network/join`),
  leaveNetwork: (p: string) => request<NetworkInfo>("POST", `/projects/${enc(p)}/network/leave`),
  readiness: (p: string) => request<Readiness>("GET", `/projects/${enc(p)}/readiness`),
  testIncident: (p: string) => request<Incident>("POST", `/projects/${enc(p)}/readiness/test-incident`),

  // egress ("what leaves my network?")
  egress: () => request<Egress>("GET", "/egress"),
  redactPreview: (text: string) => request<RedactPreview>("POST", "/egress/redact-preview", { text }),

  // settings
  settings: () => request<Settings>("GET", "/settings"),
  updateSettings: (body: SettingsUpdate) => request<Settings>("PUT", "/settings", body),
  testLlm: (body?: { provider?: ProviderId; role?: LlmRole }) => request<LlmTestResult>("POST", "/settings/test-llm", body),
  models: (provider: ProviderId = "openai") => request<{ id: string }[]>("GET", `/settings/models?provider=${provider}`),
  llmPresets: () => request<LlmPresets>("GET", "/settings/llm-presets"),

  // knowledge
  postmortems: (f: { q?: string; project?: string; limit?: number } = {}) =>
    request<Postmortem[]>("GET", `/postmortems${qs(f)}`),
  postmortem: (id: string) => request<Postmortem>("GET", `/postmortems/${enc(id)}`),
  createPostmortem: (body: PostmortemCreate) => request<Postmortem>("POST", "/postmortems", body),
  deletePostmortem: (id: string) => request<void>("DELETE", `/postmortems/${enc(id)}`),
  searchPostmortems: (query: string, limit = 10) =>
    request<PostmortemMatch[]>("POST", "/postmortems/search", { query, limit }),

  // stats / audit
  stats: (days = 7) => request<Stats>("GET", `/stats${qs({ days })}`),
  audit: (f: { limit?: number; incident_id?: string } = {}) => request<AuditEntry[]>("GET", `/audit${qs({ limit: 200, ...f })}`),

  // chaos
  chaosScenarios: () => request<ChaosScenario[]>("GET", "/chaos/scenarios"),
  runChaos: (name: string) => request<{ run_id: string; started_at: string }>("POST", `/chaos/scenarios/${enc(name)}/run`),
  recoverChaos: (name: string) => request<{ ok: boolean }>("POST", `/chaos/scenarios/${enc(name)}/recover`),
};

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.detail;
  if (e instanceof Error) return e.message;
  return String(e);
}
