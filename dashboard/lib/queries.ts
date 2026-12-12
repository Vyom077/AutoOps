"use client";
import { useQueries, useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { IncidentFilters, ProviderId, RemediationAction, IncidentDetail } from "./types";

export const qk = {
  health: ["health"] as const,
  incidents: (f: IncidentFilters) => ["incidents", f] as const,
  incident: (id: string) => ["incident", id] as const,
  stats: (days: number) => ["stats", days] as const,
  projects: ["projects"] as const,
  project: (p: string) => ["project", p] as const,
  services: (p: string) => ["services", p] as const,
  logs: (p: string, s: string, tail: number) => ["logs", p, s, tail] as const,
  settings: ["settings"] as const,
  models: ["models"] as const,
  catalog: ["catalog"] as const,
  postmortems: (f: { q?: string; project?: string }) => ["postmortems", f] as const,
  postmortem: (id: string) => ["postmortem", id] as const,
  search: (q: string) => ["postmortems", "search", q] as const,
  audit: (f: { incident_id?: string }) => ["audit", f] as const,
  chaos: ["chaos"] as const,
  composeProjects: ["compose-projects"] as const,
  readiness: (p: string) => ["readiness", p] as const,
  network: (p: string) => ["network", p] as const,
  egress: ["egress"] as const,
  deployPlan: (id: string) => ["deploy-plan", id] as const,
  deployments: (f: { incident_id?: string; project?: string }) => ["deployments", f] as const,
  deployment: (id: string) => ["deployment", id] as const,
};

export const useDeployPlan = (id: string, enabled = true) =>
  useQuery({ queryKey: qk.deployPlan(id), queryFn: () => api.deployPlan(id), enabled: !!id && enabled, retry: 0 });
export const useDeployments = (f: { incident_id?: string; project?: string } = {}) =>
  useQuery({ queryKey: qk.deployments(f), queryFn: () => api.deployments(f), refetchInterval: 15_000 });
export const useDeployment = (id: string) => useQuery({ queryKey: qk.deployment(id), queryFn: () => api.deployment(id), enabled: !!id, retry: 1 });
export const useHealth = () => useQuery({ queryKey: qk.health, queryFn: api.health, refetchInterval: 30_000, retry: 0 });
export const useIncidents = (f: IncidentFilters = {}) => useQuery({ queryKey: qk.incidents(f), queryFn: () => api.incidents(f) });
export const useIncident = (id: string) => useQuery({ queryKey: qk.incident(id), queryFn: () => api.incident(id), enabled: !!id });
export const useStats = (days: number) => useQuery({ queryKey: qk.stats(days), queryFn: () => api.stats(days) });
export const useProjects = () => useQuery({ queryKey: qk.projects, queryFn: api.projects });
export const useProject = (p: string) => useQuery({ queryKey: qk.project(p), queryFn: () => api.project(p), enabled: !!p });
export const useServices = (p: string) =>
  useQuery({ queryKey: qk.services(p), queryFn: () => api.services(p), enabled: !!p, refetchInterval: 60_000 });
export const useSettings = () => useQuery({ queryKey: qk.settings, queryFn: api.settings });
export const useModels = (provider: ProviderId = "openai", enabled = true) =>
  useQuery({ queryKey: [...qk.models, provider], queryFn: () => api.models(provider), staleTime: 60_000, enabled });
export const useLlmPresets = () => useQuery({ queryKey: ["llm-presets"] as const, queryFn: api.llmPresets, staleTime: Infinity });
export const useCatalog = () => useQuery({ queryKey: qk.catalog, queryFn: api.catalog, staleTime: Infinity });
export const usePostmortems = (f: { q?: string; project?: string } = {}) =>
  useQuery({ queryKey: qk.postmortems(f), queryFn: () => api.postmortems({ ...f, limit: 200 }) });
export const usePostmortem = (id: string) => useQuery({ queryKey: qk.postmortem(id), queryFn: () => api.postmortem(id), enabled: !!id });
export const useAudit = (f: { incident_id?: string } = {}) => useQuery({ queryKey: qk.audit(f), queryFn: () => api.audit({ ...f, limit: 500 }) });
export const useChaosScenarios = () => useQuery({ queryKey: qk.chaos, queryFn: api.chaosScenarios });
export const useComposeProjects = (enabled = true) =>
  useQuery({ queryKey: qk.composeProjects, queryFn: api.composeProjects, enabled });

/**
 * "Awaiting your approval" queue. The contract has no list-actions endpoint, so we list incidents
 * in `awaiting_approval` and read their actions from the detail endpoint.
 */
export function useApprovalQueue() {
  const list = useQuery({
    queryKey: ["approvals", "incidents"],
    queryFn: () => api.incidents({ status: "awaiting_approval", limit: 20 }),
  });
  const details = useQueries({
    queries: (list.data ?? []).map((i) => ({ queryKey: qk.incident(i.id), queryFn: () => api.incident(i.id) })),
  });
  const items: { incident: IncidentDetail; action: RemediationAction }[] = [];
  for (const d of details) {
    if (!d.data) continue;
    for (const a of d.data.actions) if (a.status === "awaiting_approval") items.push({ incident: d.data, action: a });
  }
  return { items, isLoading: list.isLoading || details.some((d) => d.isLoading) };
}

export const useReadiness = (p: string, opts: { poll?: boolean } = {}) =>
  useQuery({ queryKey: qk.readiness(p), queryFn: () => api.readiness(p), enabled: !!p, staleTime: 10_000, refetchInterval: opts.poll ? 20_000 : false });
export const useNetwork = (p: string, enabled = true) => useQuery({ queryKey: qk.network(p), queryFn: () => api.network(p), enabled: !!p && enabled });
export const useEgress = () => useQuery({ queryKey: qk.egress, queryFn: api.egress, refetchInterval: 15_000 });
