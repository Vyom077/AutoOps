/**
 * Mock of the deployment API (docs/API.md "Deployments"): plan, start, stream a log, rollback,
 * cancel. server.ts hands us the few helpers we need so this file stays self-contained.
 */
import { ApiError } from "../api";
import type { Deployment, DeployPlan, DeployStep, IncidentDetail, LiveEventMap, LiveEventType, ProjectProfile } from "../types";

interface Entry {
  dep: Deployment;
  log: string[];
  cancel: boolean;
  past: boolean;
}

export interface DeployMockHost {
  on: (method: string, pattern: string, h: (m: RegExpMatchArray, q: URLSearchParams, b: unknown) => unknown) => void;
  emit: <K extends LiveEventType>(type: K, data: LiveEventMap[K]) => void;
  getInc: (id: string) => IncidentDetail;
  project: (name: string | null) => ProjectProfile | undefined;
  mode: (project: string | null) => string;
  resolveIncident: (inc: IncidentDetail) => void;
  audit: (actor: "user" | "autoops" | "system", action: string, target: string, detail: string, incident_id?: string | null) => void;
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));
const iso = () => new Date().toISOString();
const SHA = "9fd3a1c47be2d86e0b5f1a3c7d9e2f4a6b8c0d1e";

const STEPS: Record<string, [DeployStep["id"], string][]> = {
  build: [["preflight", "Check the merge and the settings"], ["fetch", "Fetch the merged source"], ["build", "Build the image"], ["replace", "Replace the container"], ["health", "Health check"], ["verify", "Verify the incident"]],
  pull: [["preflight", "Check the merge and the settings"], ["build", "Pull the image"], ["replace", "Replace the container"], ["health", "Health check"], ["verify", "Verify the incident"]],
  webhook: [["preflight", "Check the merge and the settings"], ["build", "Call the deploy webhook"], ["replace", "Wait for the new container"], ["health", "Health check"], ["verify", "Verify the incident"]],
  rollback: [["preflight", "Check the merge and the settings"], ["replace", "Restore the previous image"], ["health", "Health check"]],
};

export function registerDeployMock(h: DeployMockHost) {
  const entries = new Map<string, Entry>();
  const order: string[] = [];
  const active = new Map<string, string>(); // project/service -> deployment id

  const out = (e: Entry, withLog = false): Deployment => ({ ...JSON.parse(JSON.stringify(e.dep)), can_cancel: e.dep.status === "running" && !e.past, log: withLog ? e.log.join("\n") : undefined });
  const publish = (e: Entry) => h.emit("deployment.updated", { ...out(e), log: null });
  const say = (e: Entry, line: string) => {
    e.log.push(line);
    h.emit("deployment.log", { id: e.dep.id, line });
  };
  const setStep = (e: Entry, id: string, status: DeployStep["status"]) => {
    const s = e.dep.steps.find((x) => x.id === id);
    if (!s) return;
    s.status = status;
    if (status === "running") s.started_at = iso();
    else s.finished_at = iso();
    publish(e);
  };
  const duration = (e: Entry) => {
    const end = e.dep.finished_at ? Date.parse(e.dep.finished_at) : Date.now();
    e.dep.duration_seconds = e.dep.started_at ? Math.round(((end - Date.parse(e.dep.started_at)) / 1000) * 10) / 10 : null;
  };

  function plan(incidentId: string): DeployPlan {
    const inc = h.getInc(incidentId);
    const profile = h.project(inc.project);
    const svc = profile?.services[inc.service ?? ""];
    const cfg = svc?.deploy;
    const labels = inc.labels ?? {};
    const p: DeployPlan = {
      can_deploy: false,
      reason: null,
      reason_code: "ok",
      incident_id: incidentId,
      project: inc.project,
      service: inc.service,
      container: svc?.container ?? null,
      method: cfg?.method ?? "none",
      repo_url: profile?.repository?.url ?? null,
      commit: labels.pr_merge_sha ?? profile?.repository?.default_branch ?? null,
      branch: profile?.repository?.default_branch ?? null,
      context: cfg?.context ?? ".",
      dockerfile: cfg?.dockerfile ?? "Dockerfile",
      image: cfg?.method === "pull" ? (cfg.image ?? null) : `${svc?.container ?? "service"}:latest`,
      image_before: `${svc?.container ?? "service"}:latest`,
      webhook_host: cfg?.webhook_url ? new URL(cfg.webhook_url).host : null,
      auto_rollback: cfg?.auto_rollback ?? true,
      health_timeout_seconds: cfg?.health_timeout_seconds ?? 90,
      downtime_note: cfg?.method === "webhook" ? "Your deploy hook decides how the container is replaced." : `The container is stopped and recreated: expect a short interruption of \`${svc?.container}\`.`,
      active_deployment_id: active.get(`${inc.project}/${inc.service}`) ?? null,
      latest_deployment_id: [...order].reverse().find((id) => entries.get(id)?.dep.incident_id === incidentId) ?? null,
    };
    const no = (code: DeployPlan["reason_code"], reason: string) => {
      p.reason_code = code;
      p.reason = reason;
      return p;
    };
    if (!svc) return no("no_service", "This incident is not tied to a known project service.");
    if (!labels.pull_request) return no("no_pr", "This incident has no fix pull request.");
    if (!profile?.repository) return no("no_repo", "This project has no repository configured.");
    if (inc.status === "resolved") return no("resolved", "This incident is already resolved.");
    if (labels.pr_state !== "merged") return no("not_merged", "The pull request is not merged yet. Merge it first (or press check).");
    if (h.mode(inc.project) === "observe") return no("observe", "Observe mode never acts. Switch this project (or the global mode) to Approval or Autonomous to deploy from here.");
    if (!cfg || cfg.method === "none") return no("no_config", `No deploy method is configured for \`${inc.service}\`. Choose one in Projects → ${inc.project} → ${inc.service} → Deploy, or deploy it yourself and press “I deployed it”.`);
    if (p.active_deployment_id) return no("in_progress", "A deployment of this service is already running.");
    p.can_deploy = true;
    return p;
  }

  async function run(e: Entry, project: ProjectProfile | undefined) {
    const d = e.dep;
    const fast = 450;
    d.status = "running";
    d.started_at = iso();
    publish(e);
    const stepLines: Record<string, string[]> = {
      preflight: [`Project ${d.project}, service ${d.service} (container ${d.container})`, `Repository ${d.repo_url} @ ${(d.commit_sha ?? "").slice(0, 12)}`, `Method: ${d.method}; image before: ${d.image_before}`],
      fetch: ["Downloading GitHub source archive ...", "Downloaded 412 KB", "Build context `demo-target/api`: 9 KB"],
      build: ["docker build -t demo-target-api:latest -f Dockerfile", "Step 1/6 : FROM python:3.15.2-slim", " ---> a46257e06c82", "Step 2/6 : WORKDIR /app", "Step 3/6 : COPY requirements.txt .", "Step 4/6 : RUN pip install --no-cache-dir -r requirements.txt", "Collecting fastapi", "Successfully installed fastapi uvicorn redis psycopg", "Step 5/6 : COPY app.py .", "Step 6/6 : CMD [\"uvicorn\", \"app:app\"]", "Successfully built 3be1c0a9d2f4", "Built demo-target-api:latest"],
      replace: [`Recreating ${d.container} from demo-target-api:latest`, "Now running image sha256:3be1c0a9d2f4"],
      health: ["health check #1: NOT ok: container running, health starting", "health check #2: ok: container running; GET /health -> 200"],
      verify: ["incident check: merged: merged, deployed and verified: resolved", "The incident is resolved: healthy service, quiet alert."],
    };
    try {
      for (const step of d.steps) {
        if (step.id === "replace" && e.cancel) throw new Error("cancelled");
        if (step.id === "replace") {
          e.past = true;
          publish(e);
        }
        setStep(e, step.id, "running");
        say(e, `==> ${step.title}`);
        const lines = d.method === "rollback" && step.id === "replace" ? [`Restoring ${d.container} to ${d.image_after}`] : (stepLines[step.id] ?? []);
        for (const ln of lines) {
          await sleep(fast / 2);
          say(e, ln);
        }
        await sleep(fast);
        if (e.cancel && !e.past) throw new Error("cancelled");
        setStep(e, step.id, "done");
        if (step.id === "replace") {
          d.image_after = d.method === "rollback" ? d.image_after : "sha256:3be1c0a9d2f4";
        }
      }
      d.status = "succeeded";
      if (d.method !== "rollback" && d.incident_id) {
        d.incident_resolved = true;
        h.resolveIncident(h.getInc(d.incident_id));
      }
    } catch (err) {
      if ((err as Error).message === "cancelled") {
        d.status = "cancelled";
        d.error = "Cancelled before the container was replaced; the running service was not touched.";
        say(e, d.error);
        for (const s of d.steps) if (s.status === "running") s.status = "failed";
      } else {
        d.status = "failed";
        d.error = String(err);
      }
    } finally {
      d.finished_at = iso();
      d.can_rollback = d.method !== "rollback" && d.status === "succeeded" && !!d.image_before && d.image_before !== d.image_after;
      duration(e);
      active.delete(`${d.project}/${d.service}`);
      publish(e);
      h.audit("autoops", `deploy_${d.status}`, `${d.project}/${d.service}`, d.error ?? `${d.method} ok`, d.incident_id);
      void project;
    }
  }

  function start(method: Deployment["method"], base: Partial<Deployment> & { project: string; service: string }): Deployment {
    const key = `${base.project}/${base.service}`;
    if (active.has(key)) throw new ApiError(409, "A deployment of this service is already running.");
    const id = crypto.randomUUID();
    const dep: Deployment = {
      id,
      incident_id: null,
      container: `${base.project}-${base.service}`,
      method,
      status: "queued",
      steps: STEPS[method].map(([sid, title]) => ({ id: sid, title, status: "pending", started_at: null, finished_at: null })),
      repo_url: null,
      commit_sha: SHA,
      image_before: "sha256:ac614e145b2b",
      image_after: null,
      error: null,
      auto_rollback: true,
      incident_resolved: false,
      rollback_of: null,
      started_by: "user",
      created_at: iso(),
      started_at: null,
      finished_at: null,
      duration_seconds: null,
      can_rollback: false,
      can_cancel: false,
      ...base,
    } as Deployment;
    const e: Entry = { dep, log: [], cancel: false, past: false };
    entries.set(id, e);
    order.push(id);
    active.set(key, id);
    h.audit("user", method === "rollback" ? "rollback_start" : "deploy_start", key, `${method} by user`, dep.incident_id);
    publish(e);
    void run(e, h.project(base.project));
    return out(e);
  }

  h.on("GET", "/incidents/{id}/deploy-plan", (m) => plan(m[1]));
  h.on("POST", "/incidents/{id}/deploy", (m) => {
    const p = plan(m[1]);
    if (!p.can_deploy) throw new ApiError(409, p.reason ?? "cannot deploy");
    const inc = h.getInc(m[1]);
    const method = (p.method === "none" ? "build" : p.method) as Deployment["method"];
    return start(method, { project: inc.project ?? "", service: inc.service ?? "", container: p.container ?? "", incident_id: inc.id, repo_url: p.repo_url, commit_sha: p.commit && p.commit.length > 12 ? p.commit : SHA, auto_rollback: p.auto_rollback });
  });
  h.on("GET", "/deployments", (_m, q) => {
    const incident = q.get("incident_id");
    const project = q.get("project");
    return [...order]
      .reverse()
      .map((id) => out(entries.get(id)!))
      .filter((d) => (!incident || d.incident_id === incident) && (!project || d.project === project));
  });
  h.on("GET", "/deployments/{id}", (m) => {
    const e = entries.get(m[1]);
    if (!e) throw new ApiError(404, "deployment not found");
    return out(e, true);
  });
  h.on("POST", "/deployments/{id}/rollback", (m) => {
    const e = entries.get(m[1]);
    if (!e) throw new ApiError(404, "deployment not found");
    if (!e.dep.can_rollback) throw new ApiError(409, "Nothing to roll back: this deployment did not replace the container.");
    return start("rollback", { project: e.dep.project, service: e.dep.service, container: e.dep.container, incident_id: e.dep.incident_id, repo_url: e.dep.repo_url, commit_sha: e.dep.commit_sha, image_before: e.dep.image_after, image_after: e.dep.image_before, rollback_of: e.dep.id });
  });
  h.on("POST", "/deployments/{id}/cancel", (m) => {
    const e = entries.get(m[1]);
    if (!e) throw new ApiError(404, "deployment not found");
    if (e.dep.status !== "running" || e.past) throw new ApiError(409, "Too late to cancel: the container is already being replaced.");
    e.cancel = true;
    say(e, "Cancel requested: stopping before the container is replaced.");
    return out(e);
  });
}
