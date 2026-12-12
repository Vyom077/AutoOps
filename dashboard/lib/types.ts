/**
 * Types copied from docs/API.md (AutoOps API contract v1).
 * Keep in sync with the contract — do not invent fields here.
 */

export type Severity = "critical" | "warning" | "info";
export type Mode = "observe" | "approval" | "autonomous";
export type SecretSource = "dashboard" | "env" | "none";
export type GitProvider = "auto" | "github" | "gitlab";
export type IncidentStatus =
  | "open"
  | "investigating"
  | "awaiting_approval"
  | "remediating"
  | "verifying"
  | "resolved"
  | "escalated";
export type StepStatus = "pending" | "running" | "completed" | "failed" | "skipped";
export type ActionStatus =
  | "proposed"
  | "awaiting_approval"
  | "approved"
  | "rejected"
  | "executing"
  | "succeeded"
  | "failed"
  | "rolled_back";
export type Approval = "auto" | "human";
export type IncidentSource = "alertmanager" | "grafana" | "generic" | "docker_events" | "chaos" | "manual" | "log_watch" | "health_probe";

export interface Incident {
  id: string;
  title: string;
  alert_name: string;
  project: string | null;
  service: string | null;
  severity: Severity;
  status: IncidentStatus;
  source: IncidentSource;
  summary: string;
  description: string;
  labels: Record<string, string>;
  annotations: Record<string, string>;
  alert_count: number;
  started_at: string;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
  mttr_seconds: number | null;
  resolved_by: "autoops" | "human" | "source" | null;
}

export type AgentName =
  | "triage"
  | "logs"
  | "metrics"
  | "changes"
  | "knowledge"
  | "rca"
  | "planner"
  | "policy"
  | "executor"
  | "verifier"
  | "postmortem";

export interface AgentStep {
  id: string;
  incident_id: string;
  agent: AgentName;
  title: string;
  status: StepStatus;
  started_at: string | null;
  finished_at: string | null;
  summary: string;
  evidence: Evidence[];
  model: string | null;
  tokens: number | null;
}

export interface Evidence {
  kind: "log" | "metric" | "event" | "change" | "postmortem" | "health";
  title: string;
  content: string;
  data?: { t: string; v: number }[];
  source?: string;
}

export type RcaCategory =
  | "crash"
  | "resource_exhaustion"
  | "dependency_down"
  | "bad_deploy"
  | "config"
  | "code_bug"
  | "data_corruption"
  | "network"
  | "unknown";

export interface RCA {
  root_cause: string;
  explanation: string;
  confidence: number;
  category: RcaCategory;
  affected_services: string[];
  evidence_refs: string[];
}

export interface RemediationAction {
  id: string;
  incident_id: string;
  action: string;
  target: string;
  params: Record<string, unknown>;
  reason: string;
  risk: "low" | "medium" | "high";
  approval: Approval;
  status: ActionStatus;
  dry_run: string;
  result: string | null;
  decided_by: string | null;
  decided_at: string | null;
  executed_at: string | null;
  created_at: string;
}

export interface IncidentDetail extends Incident {
  steps: AgentStep[];
  rca: RCA | null;
  actions: RemediationAction[];
  similar_postmortems: PostmortemMatch[];
  postmortem_id: string | null;
}

export interface Postmortem {
  id: string;
  title: string;
  project: string | null;
  service: string | null;
  incident_id: string | null;
  category: RcaCategory;
  symptoms: string;
  root_cause: string;
  resolution: string;
  markdown: string;
  tags: string[];
  created_at: string;
  source: "generated" | "seed" | "manual";
}

export interface PostmortemMatch {
  postmortem_id: string;
  title: string;
  score: number;
}

export interface PostmortemCreate {
  title: string;
  project?: string;
  service?: string;
  category: RcaCategory;
  symptoms: string;
  root_cause: string;
  resolution: string;
  markdown?: string;
  tags?: string[];
}

export interface ActionCatalogEntry {
  action: string;
  description: string;
  params_schema: Record<string, unknown>;
  risk: "low" | "medium" | "high";
}

/** GET /health. Unauthenticated callers only get `status`, `version` and `auth_required`. */
export interface Health {
  status: string;
  version: string;
  auth_required?: boolean;
  docker: boolean;
  /** "openai" | "anthropic" | "gemini" (answers the fast role), "local" or "offline". */
  llm: string;
  /** Providers that answer at least one role right now. */
  llm_providers?: ProviderId[];
  qdrant: boolean;
  /** true / false, or "not configured" when no Prometheus URL is set (lite install). */
  prometheus: boolean | "not configured";
  /** Embedded storage (SQLite + local Qdrant): the two-container "lite" install. */
  lite?: boolean;
  llm_mode?: LlmEffectiveMode;
  /** How often AutoOps looks at open fix pull / merge requests (0 = off). */
  pr_watch_interval_seconds?: number;
  git_webhook_enabled?: boolean;
}

/** `openai` = hosted providers (OpenAI, Anthropic, Gemini); the API also accepts the alias "hosted". */
export type LlmEffectiveMode = "off" | "openai" | "local";
export type ProviderId = "openai" | "anthropic" | "gemini";
export type LlmRole = "fast" | "reasoning" | "code";

export interface ProviderSetting {
  id: ProviderId;
  label: string;
  host: string;
  key_url: string;
  /** false: no embeddings API (Anthropic). */
  embeddings: boolean;
  api_key_set: boolean;
  api_key_source: SecretSource;
  base_url: string | null;
}
export interface RoleSetting {
  provider: ProviderId;
  model: string;
  help?: string;
  /** What really answers: another provider when the chosen one has no key; null = rule-based. */
  effective_provider?: ProviderId | null;
  effective_model?: string | null;
  fallback?: boolean;
  warning?: string | null;
}
export interface EmbedSetting {
  provider: ProviderId;
  model: string;
  /** null = the local hashing embedder (nothing leaves). */
  effective_provider?: ProviderId | null;
  effective_model?: string | null;
  note?: string;
}
export interface LlmPresets {
  providers: Record<ProviderId, { label: string; host: string; key_url: string; embeddings: boolean; defaults: Record<string, string | null>; models: string[]; embed_models: string[] }>;
  roles: Record<LlmRole, string>;
}
export type LlmMode = "auto" | LlmEffectiveMode;

export interface AuthMe {
  authenticated: boolean;
  auth_enabled: boolean;
}
export interface LoginResult {
  ok: true;
  expires_at: string;
}

export type DeployMethod = "none" | "build" | "pull" | "webhook";

/** How the merged fix reaches this service ("Deploy this fix"). `webhook_token` is write-only. */
export interface DeployConfig {
  method: DeployMethod;
  context?: string;
  dockerfile?: string;
  image?: string | null;
  webhook_url?: string | null;
  webhook_token_set?: boolean;
  webhook_token?: string;
  health_timeout_seconds?: number;
  auto_rollback?: boolean;
}

export interface ServiceSpec {
  container: string;
  type: string;
  health: string | null;
  critical: boolean;
  deploy?: DeployConfig | null;
}

export interface RemediationRule {
  action: string;
  targets: string[];
  approval: Approval;
}

export interface ProjectProfile {
  project: string;
  compose_project: string | null;
  description: string;
  services: Record<string, ServiceSpec>;
  telemetry: { prometheus: string | null; logs: "docker" | "loki" };
  remediation: RemediationRule[];
  /** `token` is write-only: omitted keeps the stored one, "" clears it. */
  repository: { url: string; default_branch: string; provider?: GitProvider; token_set?: boolean; token?: string } | null;
  enabled: boolean;
  mode_override: Mode | null;
}

export interface ServiceStatus {
  project: string;
  service: string;
  container: string;
  state: "running" | "exited" | "restarting" | "paused" | "missing" | "unknown";
  health: "healthy" | "unhealthy" | "starting" | "none";
  cpu_percent: number | null;
  memory_bytes: number | null;
  memory_limit_bytes: number | null;
  restart_count: number;
  image: string | null;
  uptime_seconds: number | null;
  open_incidents: number;
}

export interface ComposeProject {
  name: string;
  containers: number;
}

export interface Settings {
  mode: Mode;
  auto_remediation_enabled: boolean;
  max_auto_actions_per_hour: number;
  verification_timeout_seconds: number;
  investigation_log_lines: number;
  dedupe_window_minutes: number;
  llm: {
    provider: "openai";
    mode: LlmMode;
    base_url: string | null;
    api: "responses" | "chat";
    redact: boolean;
    api_key_set: boolean;
    api_key_source?: SecretSource;
    providers?: Record<ProviderId, ProviderSetting>;
    roles?: Record<LlmRole, RoleSetting>;
    embed?: EmbedSetting;
    model_fast: string;
    model_reasoning: string;
    model_code: string;
    embed_model: string;
    temperature: number;
  };
  integrations: {
    slack_webhook_set: boolean;
    slack_channel: string | null;
    github_token_set: boolean;
    github_token_source?: SecretSource;
    gitlab_token_set: boolean;
    gitlab_token_source?: SecretSource;
  };
}

/** PUT /settings body: same shape, secrets are write-only (omit = keep, "" = clear). */
export interface SettingsUpdate extends Omit<Settings, "llm" | "integrations"> {
  llm: Omit<Settings["llm"], "providers" | "roles" | "embed"> & {
    api_key?: string;
    providers?: Partial<Record<ProviderId, { api_key?: string; base_url?: string | null }>>;
    roles?: Partial<Record<LlmRole, { provider?: ProviderId; model?: string }>>;
    embed?: { provider?: ProviderId; model?: string };
  };
  integrations: Settings["integrations"] & { slack_webhook?: string; github_token?: string; gitlab_token?: string };
}

export interface LlmTestResult {
  ok: boolean;
  provider?: ProviderId;
  /** Model ids the key can use (when the provider can list them). */
  models?: string[];
  model: string;
  latency_ms: number;
  error?: string;
}

export interface Stats {
  open_incidents: number;
  resolved_incidents: number;
  mttr_seconds_avg: number | null;
  mttr_seconds_p50: number | null;
  autonomy_rate: number;
  actions_executed: number;
  actions_failed: number;
  by_severity: Record<Severity, number>;
  by_category: Record<string, number>;
  timeseries: { date: string; incidents: number; resolved: number; mttr_seconds_avg: number | null }[];
  estimated_minutes_saved: number;
}

export interface AuditEntry {
  id: string;
  at: string;
  actor: "autoops" | "user" | "system";
  action: string;
  target: string;
  detail: string;
  incident_id: string | null;
}

export interface ChaosScenario {
  name: string;
  title: string;
  description: string;
  project: string;
  expected_alerts: string[];
  expected_fix: string;
}

export interface IncidentFilters {
  status?: IncidentStatus | "";
  project?: string;
  severity?: Severity | "";
  q?: string;
  limit?: number;
  offset?: number;
}

export interface ManualIncident {
  title: string;
  project: string;
  service: string;
  severity: Severity;
  description: string;
}

/** SSE event map: `event: <type>` → payload. */
export interface LiveEventMap {
  "incident.created": Incident;
  "incident.updated": Incident;
  "step.updated": AgentStep;
  "action.updated": RemediationAction;
  "rca.ready": { incident_id: string; rca: RCA };
  "postmortem.created": Postmortem;
  "service.health": ServiceStatus;
  "deployment.updated": Deployment;
  "deployment.log": { id: string; line: string };
  ping: Record<string, never>;
}
export type LiveEventType = keyof LiveEventMap;
export type LiveEvent = { [K in LiveEventType]: { type: K; data: LiveEventMap[K] } }[LiveEventType];
export const LIVE_EVENT_TYPES: LiveEventType[] = [
  "incident.created",
  "incident.updated",
  "step.updated",
  "action.updated",
  "rca.ready",
  "postmortem.created",
  "service.health",
  "deployment.updated",
  "deployment.log",
  "ping",
];

/* ---------------------------------------------------------------- deploying a merged fix */

export type DeploymentStatus = "queued" | "running" | "succeeded" | "failed" | "rolled_back" | "cancelled";
export type DeployStepStatus = "pending" | "running" | "done" | "warning" | "failed" | "skipped";

export interface DeployStep {
  id: "preflight" | "fetch" | "build" | "replace" | "health" | "verify";
  title: string;
  status: DeployStepStatus;
  started_at: string | null;
  finished_at: string | null;
}

/** GET /deployments/{id} (with `log`), list entries and `deployment.updated` events (without). */
export interface Deployment {
  id: string;
  incident_id: string | null;
  project: string;
  service: string;
  container: string;
  method: "build" | "pull" | "webhook" | "rollback";
  status: DeploymentStatus;
  steps: DeployStep[];
  repo_url: string | null;
  commit_sha: string | null;
  image_before: string | null;
  image_after: string | null;
  error: string | null;
  auto_rollback: boolean;
  incident_resolved: boolean;
  rollback_of: string | null;
  started_by: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
  can_rollback: boolean;
  can_cancel: boolean;
  log?: string | null;
}

/** GET /incidents/{id}/deploy-plan: what the button would do (the confirm dialog) and whether it can. */
export interface DeployPlan {
  can_deploy: boolean;
  reason: string | null;
  reason_code: "ok" | "observe" | "no_config" | "no_pr" | "no_repo" | "no_service" | "no_docker" | "not_merged" | "in_progress" | "resolved";
  incident_id: string;
  project: string | null;
  service: string | null;
  container: string | null;
  method: DeployMethod;
  repo_url: string | null;
  commit: string | null;
  branch: string | null;
  context: string | null;
  dockerfile: string | null;
  image: string | null;
  image_before: string | null;
  webhook_host: string | null;
  auto_rollback: boolean;
  health_timeout_seconds: number;
  downtime_note: string | null;
  active_deployment_id: string | null;
  latest_deployment_id: string | null;
}

/** Result of looking up an incident's fix pull request (POST /incidents/{id}/check-pr). */
export interface PrCheck {
  pr_state: "open" | "merged" | "closed" | "unknown";
  resolved: boolean;
  detail: string;
}

/* ---------------------------------------------------------------- v2: network, readiness, egress */

export interface NetworkInfo {
  self_container: string | null;
  networks: { name: string; joined: boolean; containers: string[] }[];
}

export type CheckStatus = "ok" | "warn" | "fail" | "skipped";
export type CheckId =
  | "containers_found"
  | "docker_logs"
  | "network_reachable"
  | "health_urls"
  | "metrics"
  | "log_watch"
  | "repository"
  | "source_mapping"
  | "policy"
  | "llm";
export type CheckAction = "join_network" | "open_settings" | "open_project";
export interface ReadinessCheck {
  id: CheckId;
  title: string;
  status: CheckStatus;
  detail: string;
  fix: string | null;
  action: CheckAction | null;
}
export interface Readiness {
  project: string;
  ready: boolean;
  passed: number;
  total: number;
  checks: ReadinessCheck[];
}

export interface EgressDestination {
  id: "llm" | "anthropic" | "gemini" | "github" | "gitlab" | "slack";
  name: string;
  host: string | null;
  purpose: string;
  enabled: boolean;
  data: string[];
}
export interface EgressCall {
  at: string;
  destination: "llm" | "anthropic" | "gemini" | "github" | "gitlab" | "slack";
  bytes: number;
  redactions: number;
}
export interface Egress {
  llm_mode: LlmEffectiveMode;
  redact: boolean;
  redact_ips: boolean;
  destinations: EgressDestination[];
  last_calls: EgressCall[];
  totals_24h: { calls: number; bytes: number; redactions: number };
}
export interface RedactPreview {
  redacted: string;
  findings: { kind: string; count: number }[];
}

/** Labels AutoOps keeps for its own bookkeeping; never shown to people. */
export const INTERNAL_LABELS = ["pr_image_id", "pr_checked_at", "pr_merge_noted", "pr_closed_noted", "chaos_run_id", "test"] as const;
