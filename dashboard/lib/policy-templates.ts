/**
 * Remediation policy templates for the Add-project wizard. A template is turned into the plain
 * `remediation` rules of the project profile (nothing new on the wire).
 */
import type { Approval, RemediationRule, ServiceSpec } from "./types";

export type PolicyTemplateId = "observe" | "safe" | "full";

export const DATASTORE_TYPES = ["postgres", "mysql", "redis", "qdrant", "mongo", "mariadb", "elasticsearch", "kafka", "rabbitmq"];

export const isDatastore = (type: string) => DATASTORE_TYPES.includes(type);

export const POLICY_TEMPLATES: { id: PolicyTemplateId; title: string; tagline: string; points: string[] }[] = [
  {
    id: "observe",
    title: "Observe only",
    tagline: "Nothing runs on its own.",
    points: ["AutoOps diagnoses and proposes a fix", "Every action waits for your click", "A good first week for a new project"],
  },
  {
    id: "safe",
    title: "Safe auto-fix",
    tagline: "Restart stateless services automatically.",
    points: ["Apps, web and workers: restart runs by itself", "Databases and caches: always ask a human", "Recommended starting point"],
  },
  {
    id: "full",
    title: "Full",
    tagline: "Everything low-risk runs by itself.",
    points: ["Restarts and starts run by themselves, databases included", "Scale, rollback, flush and pull requests still ask", "Pairs well with a repository and Approval mode while you build trust"],
  },
];

export function buildRules(template: PolicyTemplateId, services: Record<string, Pick<ServiceSpec, "type">>, opts: { hasRepo?: boolean } = {}): RemediationRule[] {
  const names = Object.keys(services);
  const of = (pred: (type: string) => boolean) => names.filter((n) => pred(services[n].type));
  const stateless = of((t) => !isDatastore(t));
  const datastores = of(isDatastore);
  const out: RemediationRule[] = [];
  const add = (action: string, targets: string[], approval: Approval) => {
    if (targets.length) out.push({ action, targets, approval });
  };

  if (template === "observe") {
    add("restart_container", names, "human");
    add("kill_idle_pg_connections", of((t) => t === "postgres"), "human");
    add("kill_idle_mysql_connections", of((t) => t === "mysql"), "human");
    add("kill_slow_mongo_operations", of((t) => t === "mongo"), "human");
    add("flush_redis_keys", of((t) => t === "redis"), "human");
    return out;
  }
  if (template === "safe") {
    add("restart_container", stateless, "auto");
    add("restart_container", datastores, "human");
    add("kill_idle_pg_connections", of((t) => t === "postgres"), "human");
    add("kill_idle_mysql_connections", of((t) => t === "mysql"), "human");
    add("kill_slow_mongo_operations", of((t) => t === "mongo"), "human");
    add("flush_redis_keys", of((t) => t === "redis"), "human");
    return out;
  }
  // full
  add("restart_container", names, "auto");
  add("start_container", names, "auto");
  add("kill_idle_pg_connections", of((t) => t === "postgres"), "auto");
  add("kill_idle_mysql_connections", of((t) => t === "mysql"), "auto");
  add("kill_slow_mongo_operations", of((t) => t === "mongo"), "human");
  add("flush_redis_keys", of((t) => t === "redis"), "human");
  add("scale_service", of((t) => t === "worker" || t === "app"), "human");
  add("rollback_image", of((t) => t === "app" || t === "frontend"), "human");
  if (opts.hasRepo) add("open_pull_request", of((t) => t === "app"), "human");
  return out;
}

/** Suggested health URL for a container, from the service type's usual port (a hint, the user confirms). */
export function suggestHealthUrl(container: string, type: string): string | null {
  switch (type) {
    case "app":
      return `http://${container}:8000/health`;
    case "frontend":
    case "proxy":
      return `http://${container}:80/`;
    case "qdrant":
      return `http://${container}:6333/readyz`;
    default:
      return null;
  }
}
