"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, errorMessage } from "./api";
import { qk } from "./queries";
import type { Deployment, IncidentDetail, Mode, RemediationAction, Settings, SettingsUpdate } from "./types";

/** Settings PUT with the full current shape (secrets omitted → kept). */
export function settingsToUpdate(s: Settings): SettingsUpdate {
  return { ...s, llm: { ...s.llm }, integrations: { ...s.integrations } };
}

export function useSaveSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SettingsUpdate) => api.updateSettings(body),
    onSuccess: (s) => {
      qc.setQueryData(qk.settings, s);
      qc.invalidateQueries({ queryKey: qk.health });
      qc.invalidateQueries({ queryKey: qk.egress });
      qc.invalidateQueries({ queryKey: ["readiness"] });
    },
    onError: (e) => toast.error("Couldn't save settings", { description: errorMessage(e) }),
  });
}

export function useSetMode() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (mode: Mode) => {
      const current = qc.getQueryData<Settings>(qk.settings) ?? (await api.settings());
      return api.updateSettings({ ...settingsToUpdate(current), mode });
    },
    onMutate: async (mode) => {
      await qc.cancelQueries({ queryKey: qk.settings });
      const prev = qc.getQueryData<Settings>(qk.settings);
      if (prev) qc.setQueryData<Settings>(qk.settings, { ...prev, mode });
      return { prev };
    },
    onSuccess: (s) => {
      qc.setQueryData(qk.settings, s);
      qc.invalidateQueries({ queryKey: ["deploy-plan"] }); // Observe mode forbids deploying
      toast.success(s.mode === "autonomous" ? "Autonomous mode on" : s.mode === "observe" ? "Observe mode on" : "Approval mode on", {
        description:
          s.mode === "autonomous"
            ? "Low-risk actions allowed by policy run automatically. High-risk ones still ask."
            : s.mode === "observe"
              ? "AutoOps watches and proposes, but never acts. Nothing is executed."
              : "Every remediation waits for a human click.",
      });
    },
    onError: (e, _m, ctx) => {
      if (ctx?.prev) qc.setQueryData(qk.settings, ctx.prev);
      toast.error("Couldn't change mode", { description: errorMessage(e) });
    },
  });
}

function patchAction(qc: ReturnType<typeof useQueryClient>, a: Pick<RemediationAction, "incident_id" | "id">, patch: Partial<RemediationAction>) {
  qc.setQueryData<IncidentDetail>(qk.incident(a.incident_id), (old) =>
    old ? { ...old, actions: old.actions.map((x) => (x.id === a.id ? { ...x, ...patch } : x)) } : old,
  );
}

export function useDecideAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ action, decision, note }: { action: RemediationAction; decision: "approve" | "reject"; note?: string }) =>
      decision === "approve" ? api.approve(action.incident_id, action.id, note) : api.reject(action.incident_id, action.id, note),
    onMutate: ({ action, decision }) => {
      patchAction(qc, action, { status: decision === "approve" ? "approved" : "rejected", decided_by: "you" });
    },
    onSuccess: (a, { decision }) => {
      patchAction(qc, a, a);
      qc.invalidateQueries({ queryKey: ["approvals"] });
      if (decision === "approve") toast.success(`Approved ${a.action} → ${a.target}`, { description: "Executing now. You'll see verification live." });
      else toast(`Rejected ${a.action} → ${a.target}`);
    },
    onError: (e, { action }) => {
      patchAction(qc, action, { status: action.status, decided_by: action.decided_by });
      toast.error("Decision failed", { description: errorMessage(e) });
    },
  });
}

export function useCheckPr() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, deployed }: { id: string; deployed?: boolean }) => api.checkPr(id, deployed),
    onSuccess: (res, { id }) => {
      qc.invalidateQueries({ queryKey: qk.incident(id) });
      qc.invalidateQueries({ queryKey: ["incidents"] });
      if (res.resolved) toast.success("Fix merged and verified: incident resolved", { description: res.detail });
      else toast.message(res.detail);
    },
    onError: (e) => toast.error("Couldn't check the pull request", { description: errorMessage(e) }),
  });
}

export function useDeploy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deploy(id),
    onSuccess: (dep) => {
      qc.setQueryData(qk.deployment(dep.id), dep);
      qc.invalidateQueries({ queryKey: ["deployments"] });
      qc.invalidateQueries({ queryKey: ["deploy-plan"] });
    },
    onError: (e) => toast.error("Couldn't start the deployment", { description: errorMessage(e) }),
  });
}

export function useDeploymentCommand() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, cmd }: { id: string; cmd: "rollback" | "cancel" }) => (cmd === "rollback" ? api.rollbackDeployment(id) : api.cancelDeployment(id)),
    onSuccess: (dep, { cmd }) => {
      qc.setQueryData(qk.deployment(dep.id), (old: Deployment | undefined) => ({ ...old, ...dep, log: old?.log ?? dep.log }));
      qc.invalidateQueries({ queryKey: ["deployments"] });
      toast.success(cmd === "rollback" ? "Rolling back…" : "Cancel requested: stopping before the container is replaced");
    },
    onError: (e, { cmd }) => toast.error(cmd === "rollback" ? "Couldn't roll back" : "Couldn't cancel", { description: errorMessage(e) }),
  });
}

export function useIncidentCommand() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, cmd, note }: { id: string; cmd: "investigate" | "resolve" | "escalate"; note?: string }) =>
      cmd === "investigate" ? api.investigate(id) : cmd === "resolve" ? api.resolve(id, note) : api.escalate(id, note),
    onSuccess: (res, { id, cmd }) => {
      if (cmd === "investigate") qc.setQueryData(qk.incident(id), res);
      else qc.setQueryData<IncidentDetail>(qk.incident(id), (old) => (old ? { ...old, ...res } : old));
      qc.invalidateQueries({ queryKey: ["incidents"] });
      qc.invalidateQueries({ queryKey: ["approvals"] });
      toast.success(cmd === "investigate" ? "Re-investigating — agents restarted" : cmd === "resolve" ? "Incident resolved" : "Incident escalated");
    },
    onError: (e) => toast.error("Command failed", { description: errorMessage(e) }),
  });
}

/** Connect AutoOps to the project's Docker networks, then refresh everything that depends on it. */
export function useJoinNetwork() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (project: string) => api.joinNetwork(project),
    onSuccess: (info, project) => {
      qc.setQueryData(qk.network(project), info);
      qc.invalidateQueries({ queryKey: qk.readiness(project) });
      qc.invalidateQueries({ queryKey: ["services", project] });
      const n = info.networks.filter((x) => x.joined).length;
      toast.success(`AutoOps joined ${n} network${n === 1 ? "" : "s"}`, { description: "Your containers were not changed." });
    },
    onError: (e) => toast.error("Couldn't join the network", { description: errorMessage(e) }),
  });
}

/** Creates a harmless test incident for a project and returns it (callers navigate to it). */
export function useTestIncident() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (project: string) => api.testIncident(project),
    onSuccess: (inc) => {
      qc.invalidateQueries({ queryKey: ["incidents"] });
      toast.success("Test incident sent", { description: "The agents are investigating. No action is executed." });
      return inc;
    },
    onError: (e) => toast.error("Couldn't send the test incident", { description: errorMessage(e) }),
  });
}
