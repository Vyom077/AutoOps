/**
 * Pure helpers for the v2 part of the in-browser mock: redaction preview, network layout and
 * the readiness checks. They get the mock state passed in; nothing here touches the store.
 */
import type { ProjectProfile, Readiness, ReadinessCheck, RedactPreview, ServiceStatus, NetworkInfo } from "../types";
import { detectProvider, providerLabel } from "../git-provider";

/* ------------------------------------------------------------------ redaction */

const RULES: { kind: string; re: RegExp; replace?: (m: string, ...g: string[]) => string; ipsOnly?: boolean }[] = [
  { kind: "private_key", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g },
  { kind: "jwt", re: /\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}/g },
  { kind: "api_key", re: /\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b/g },
  { kind: "url_credentials", re: /\b([a-z][a-z0-9+.-]*:\/\/)[^\s:@/]+:[^\s@/]+@/gi, replace: (_m, scheme) => `${scheme}[REDACTED:url_credentials]@` },
  { kind: "bearer", re: /\b(Authorization:\s*)?Bearer\s+[A-Za-z0-9._~+/-]{8,}=*/gi, replace: (_m, pre) => `${pre ?? ""}Bearer [REDACTED:bearer]` },
  { kind: "password", re: /\b(password|passwd|pwd|secret|token|api[_-]?key)(\s*[=:]\s*)("[^"]*"|'[^']*'|[^\s,;&]+)/gi, replace: (_m, k, sep) => `${k}${sep}[REDACTED:password]` },
  { kind: "email", re: /[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g },
  { kind: "card", re: /\b(?:\d[ -]?){13,19}\b/g },
  { kind: "ip", re: /\b(?:\d{1,3}\.){3}\d{1,3}\b/g, ipsOnly: true },
];

export function redactPreview(text: string, redactIps = false): RedactPreview {
  let out = text;
  const findings: RedactPreview["findings"] = [];
  for (const rule of RULES) {
    if (rule.ipsOnly && !redactIps) continue;
    let n = 0;
    out = out.replace(rule.re, (...args) => {
      const m = args[0] as string;
      // don't double-redact text that is already a placeholder
      if (m.includes("[REDACTED")) return m;
      n++;
      return rule.replace ? rule.replace(m, ...(args.slice(1, -2) as string[])) : `[REDACTED:${rule.kind}]`;
    });
    if (n) findings.push({ kind: rule.kind, count: n });
  }
  return { redacted: out, findings };
}

/* ------------------------------------------------------------------ networks */

export function defaultNetworks(p: ProjectProfile): { name: string; containers: string[] }[] {
  const base = p.compose_project || p.project;
  const all = Object.values(p.services).map((s) => s.container);
  const nets = [{ name: `${base}_default`, containers: all }];
  const backend = Object.entries(p.services)
    .filter(([, s]) => ["app", "postgres", "mysql", "mongo", "redis", "qdrant", "worker"].includes(s.type))
    .map(([, s]) => s.container);
  if (backend.length >= 3 && backend.length < all.length) nets.push({ name: `${base}_backend`, containers: backend });
  return nets;
}

export function networkInfo(nets: { name: string; joined: boolean; containers: string[] }[]): NetworkInfo {
  return { self_container: "autoops", networks: nets };
}

/* ------------------------------------------------------------------ readiness */

export interface ReadinessInput {
  profile: ProjectProfile;
  services: ServiceStatus[];
  nets: { name: string; joined: boolean }[];
  llmEffective: "off" | "openai" | "local";
  llmKeySet: boolean;
  /** short names of the providers answering right now, e.g. ["OpenAI", "Claude"] */
  llmProviders?: string[];
  llmMode: string;
  githubTokenSet: boolean;
  gitlabTokenSet?: boolean;
}

export function computeReadiness(i: ReadinessInput): Readiness {
  const { profile: p } = i;
  const specs = Object.entries(p.services);
  const checks: ReadinessCheck[] = [];
  const add = (c: ReadinessCheck) => checks.push(c);

  const found = i.services.filter((s) => s.state !== "missing").length;
  add({
    id: "containers_found",
    title: "Containers found",
    status: found === specs.length && specs.length > 0 ? "ok" : found > 0 ? "warn" : "fail",
    detail: `${found} of ${specs.length} containers are running in Docker.`,
    fix: found === specs.length && specs.length > 0 ? null : "Start the missing containers (docker compose up -d), or fix the container names in the project.",
    action: found === specs.length && specs.length > 0 ? null : "open_project",
  });
  add({ id: "docker_logs", title: "Docker logs readable", status: "ok", detail: "Log tails were read from every container.", fix: null, action: null });

  const unjoined = i.nets.filter((n) => !n.joined);
  add({
    id: "network_reachable",
    title: "AutoOps can reach the project's network",
    status: unjoined.length ? "fail" : "ok",
    detail: unjoined.length ? `Not connected to ${unjoined.map((n) => n.name).join(", ")}.` : `Connected to ${i.nets.length} network${i.nets.length === 1 ? "" : "s"}; containers resolve by name.`,
    fix: unjoined.length ? "AutoOps joins your project's network so it can probe health URLs and read container status. Your containers are not changed." : null,
    action: unjoined.length ? "join_network" : null,
  });

  const appLike = specs.filter(([, s]) => ["app", "frontend", "proxy"].includes(s.type));
  const missingHealth = appLike.filter(([, s]) => !s.health).map(([n]) => n);
  add({
    id: "health_urls",
    title: "Health URLs",
    status: !appLike.length ? "skipped" : missingHealth.length === appLike.length ? "warn" : missingHealth.length ? "warn" : "ok",
    detail: !appLike.length ? "No web services to probe." : missingHealth.length ? `No health URL for ${missingHealth.join(", ")}.` : `${appLike.length} service${appLike.length === 1 ? " is" : "s are"} probed every 15 s.`,
    fix: missingHealth.length ? "Add a health URL (for example http://service:8000/health) so a stuck app is noticed even when its container is still running." : null,
    action: missingHealth.length ? "open_project" : null,
  });
  add(
    p.telemetry.prometheus
      ? { id: "metrics", title: "Metrics (Prometheus)", status: "ok", detail: `Queried from ${p.telemetry.prometheus}.`, fix: null, action: null }
      : { id: "metrics", title: "Metrics (Prometheus)", status: "skipped", detail: "No Prometheus URL configured. The metrics agent skips; that is fine.", fix: null, action: null },
  );
  add({ id: "log_watch", title: "Log error-burst detection", status: "ok", detail: "Watching container logs: 15 error lines in 60 s raise an incident.", fix: null, action: null });

  if (!p.repository) {
    add({ id: "repository", title: "Repository for code-fix pull requests", status: "warn", detail: "No repository linked. AutoOps can restart and roll back, but cannot open a fix PR.", fix: "Optional: add the GitHub or GitLab repository URL and a token to let AutoOps propose code fixes as pull requests.", action: "open_project" });
    add({ id: "source_mapping", title: "Stack traces map to source files", status: "skipped", detail: "Needs a linked repository.", fix: null, action: null });
  } else if (!p.repository.token_set && !(detectProvider(p.repository.url, p.repository.provider) === "gitlab" ? i.gitlabTokenSet : i.githubTokenSet)) {
    add({ id: "repository", title: "Repository for code-fix pull requests", status: "fail", detail: `${p.repository.url} is linked but no ${providerLabel(detectProvider(p.repository.url, p.repository.provider))} token is set.`, fix: "Add a token for this project, or a global token in Settings → Integrations.", action: "open_settings" });
    add({ id: "source_mapping", title: "Stack traces map to source files", status: "skipped", detail: "Needs a working repository token.", fix: null, action: null });
  } else {
    add({ id: "repository", title: "Repository for code-fix pull requests", status: "ok", detail: `${p.repository.url} (${p.repository.default_branch}) with a token.`, fix: null, action: null });
    add({ id: "source_mapping", title: "Stack traces map to source files", status: "ok", detail: "File paths in tracebacks resolve to files in the repository.", fix: null, action: null });
  }

  const rules = p.remediation.reduce((n, r) => n + r.targets.length, 0);
  const autos = p.remediation.filter((r) => r.approval === "auto").reduce((n, r) => n + r.targets.length, 0);
  add({
    id: "policy",
    title: "Remediation policy",
    status: rules ? "ok" : "warn",
    detail: !rules ? "No actions are allowed." : autos ? `${rules} allowed actions, ${autos} may run automatically.` : `${rules} allowed actions; every one waits for a click (observe only).`,
    fix: rules ? null : "AutoOps can diagnose but not fix anything. Allow at least a restart in the project's policy.",
    action: rules ? null : "open_project",
  });

  const llmBad = i.llmMode === "openai" && !i.llmKeySet;
  add({
    id: "llm",
    title: "AI model",
    status: llmBad ? "fail" : "ok",
    detail: llmBad ? "LLM mode is hosted but no LLM key is set (OpenAI, Anthropic or Gemini)." : i.llmEffective === "off" ? "Off: rule-based diagnosis, nothing leaves your network." : i.llmEffective === "local" ? "Local model inside your network." : `${(i.llmProviders?.length ? i.llmProviders : ["OpenAI"]).join(" + ")}, with redaction before anything is sent.`,
    fix: llmBad ? "Add an LLM key in Settings, or switch the LLM mode to Off or Local." : null,
    action: llmBad ? "open_settings" : null,
  });

  const passed = checks.filter((c) => c.status === "ok" || c.status === "skipped").length;
  return { project: p.project, ready: !checks.some((c) => c.status === "fail"), passed, total: checks.length, checks };
}
