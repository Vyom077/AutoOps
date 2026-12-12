"use client";
/**
 * Real-time layer: subscribes to `GET /events/stream` (or the mock event bus) and folds every
 * event into the TanStack Query cache so all screens update without polling.
 */
import { useEffect, useSyncExternalStore } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { getConfig } from "./config";
import { resolveSource } from "./datasource";
import { recordActivity } from "./activity";
import { qk } from "./queries";
import { LIVE_EVENT_TYPES, type Deployment, type Incident, type IncidentDetail, type LiveEvent, type ServiceStatus } from "./types";
import { incidentHref } from "@/lib/routes";

export type LiveStatus = "connecting" | "open" | "reconnecting" | "closed";
let status: LiveStatus = "connecting";
let lastEventAt = 0;
const statusListeners = new Set<() => void>();
function setStatus(s: LiveStatus) {
  if (s === status) return;
  status = s;
  statusListeners.forEach((l) => l());
}
export function useLiveStatus() {
  return useSyncExternalStore(
    (l) => {
      statusListeners.add(l);
      return () => statusListeners.delete(l);
    },
    () => status,
    () => "connecting" as LiveStatus,
  );
}
/** Client-side navigation from non-React code (toasts); registered by Providers. */
let navigate: (href: string) => void = () => {};
export function setNavigator(fn: (href: string) => void) {
  navigate = fn;
}
export function navigateTo(href: string) {
  navigate(href);
}

export function getLastEventAt() {
  return lastEventAt;
}

/** Other components can listen to raw events (e.g. Chaos Lab waits for incident.created). */
const eventListeners = new Set<(e: LiveEvent) => void>();
export function onLiveEvent(fn: (e: LiveEvent) => void) {
  eventListeners.add(fn);
  return () => {
    eventListeners.delete(fn);
  };
}

function isActive(i: Incident) {
  return i.status !== "resolved" && i.status !== "escalated";
}

let listTimer: ReturnType<typeof setTimeout> | null = null;
function invalidateListsSoon(qc: QueryClient) {
  if (listTimer) return;
  listTimer = setTimeout(() => {
    listTimer = null;
    qc.invalidateQueries({ queryKey: ["incidents"] });
  }, 900);
}

let statsTimer: ReturnType<typeof setTimeout> | null = null;
function invalidateStatsSoon(qc: QueryClient) {
  if (statsTimer) return;
  statsTimer = setTimeout(() => {
    statsTimer = null;
    qc.invalidateQueries({ queryKey: ["stats"] });
    qc.invalidateQueries({ queryKey: ["audit"] });
  }, 1200);
}

export function applyEvent(qc: QueryClient, ev: LiveEvent) {
  switch (ev.type) {
    case "incident.created":
    case "incident.updated": {
      const inc = ev.data;
      // detail
      qc.setQueryData<IncidentDetail>(qk.incident(inc.id), (old) => (old ? { ...old, ...inc } : old));
      // every cached list
      let foundAnywhere = false;
      qc.setQueriesData<Incident[]>({ queryKey: ["incidents"] }, (old) => {
        if (!old) return old;
        const idx = old.findIndex((x) => x.id === inc.id);
        if (idx >= 0) {
          foundAnywhere = true;
          const next = old.slice();
          next[idx] = inc;
          return next;
        }
        return old;
      });
      // status changes may move incidents between filtered lists → refetch (debounced)
      if (ev.type === "incident.created" || !foundAnywhere) qc.invalidateQueries({ queryKey: ["incidents"] });
      else invalidateListsSoon(qc);
      if (ev.type === "incident.created") {
        toast(`New ${inc.severity} incident`, {
          description: inc.title,
          action: { label: "Open", onClick: () => navigate(incidentHref(inc.id)) },
        });
      }
      if (inc.status === "awaiting_approval" || !isActive(inc)) qc.invalidateQueries({ queryKey: ["approvals"] });
      invalidateStatsSoon(qc);
      break;
    }
    case "step.updated": {
      const step = ev.data;
      qc.setQueryData<IncidentDetail>(qk.incident(step.incident_id), (old) => {
        if (!old) return old;
        const steps = old.steps.some((s) => s.id === step.id) ? old.steps.map((s) => (s.id === step.id ? step : s)) : [...old.steps, step];
        return { ...old, steps };
      });
      // knowledge agent produces similar_postmortems which isn't carried by the event payload
      if (step.agent === "knowledge" && step.status === "completed") qc.invalidateQueries({ queryKey: qk.incident(step.incident_id) });
      break;
    }
    case "action.updated": {
      const a = ev.data;
      qc.setQueryData<IncidentDetail>(qk.incident(a.incident_id), (old) => {
        if (!old) return old;
        const actions = old.actions.some((x) => x.id === a.id) ? old.actions.map((x) => (x.id === a.id ? a : x)) : [...old.actions, a];
        return { ...old, actions };
      });
      qc.invalidateQueries({ queryKey: ["approvals"] });
      invalidateStatsSoon(qc);
      break;
    }
    case "rca.ready":
      qc.setQueryData<IncidentDetail>(qk.incident(ev.data.incident_id), (old) => (old ? { ...old, rca: ev.data.rca } : old));
      break;
    case "postmortem.created": {
      const pm = ev.data;
      qc.invalidateQueries({ queryKey: ["postmortems"] });
      if (pm.incident_id) qc.setQueryData<IncidentDetail>(qk.incident(pm.incident_id), (old) => (old ? { ...old, postmortem_id: pm.id } : old));
      qc.setQueryData(qk.postmortem(pm.id), pm);
      break;
    }
    case "service.health": {
      const s = ev.data;
      qc.setQueryData<ServiceStatus[]>(qk.services(s.project), (old) => {
        if (!old) return old;
        const idx = old.findIndex((x) => x.service === s.service);
        if (idx < 0) return [...old, s];
        const next = old.slice();
        next[idx] = s;
        return next;
      });
      break;
    }
    case "deployment.updated": {
      const dep = ev.data;
      qc.setQueryData<Deployment>(qk.deployment(dep.id), (old) => ({ ...dep, log: old?.log ?? null }));
      qc.invalidateQueries({ queryKey: ["deployments"] });
      qc.invalidateQueries({ queryKey: ["deploy-plan"] });
      if (dep.incident_id && dep.status !== "running" && dep.status !== "queued") {
        qc.invalidateQueries({ queryKey: qk.incident(dep.incident_id) });
        qc.invalidateQueries({ queryKey: ["incidents"] });
      }
      break;
    }
    case "deployment.log":
      break; // streamed lines are consumed by the deployment console (onLiveEvent), not cached
    case "ping":
      break;
  }
}

/** Mount once (in Providers). Opens the stream and keeps it alive. */
export function useLiveEvents(enabled = true) {
  const qc = useQueryClient();
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let cleanup: (() => void) | null = null;

    const handle = (ev: LiveEvent) => {
      lastEventAt = Date.now();
      setStatus("open");
      applyEvent(qc, ev);
      recordActivity(ev);
      eventListeners.forEach((fn) => fn(ev));
    };

    resolveSource().then(async (source) => {
      if (cancelled) return;
      if (source === "mock") {
        const { subscribeMock } = await import("./mock/server");
        if (cancelled) return;
        setStatus("open");
        cleanup = subscribeMock(handle);
        return;
      }
      const es = new EventSource(`${getConfig().apiUrl}/events/stream`, { withCredentials: true });
      es.onopen = () => {
        setStatus("open");
        // we may have missed events while disconnected
        qc.invalidateQueries();
      };
      es.onerror = () => {
        const closed = es.readyState === EventSource.CLOSED;
        setStatus(closed ? "closed" : "reconnecting");
        // a closed stream usually means the session ended: let /auth/me decide whether to show the login
        if (closed) qc.invalidateQueries({ queryKey: ["auth", "me"] });
      };
      for (const type of LIVE_EVENT_TYPES) {
        es.addEventListener(type, (msg) => {
          try {
            const data = JSON.parse((msg as MessageEvent<string>).data || "{}");
            handle({ type, data } as LiveEvent);
          } catch {
            /* malformed event */
          }
        });
      }
      cleanup = () => es.close();
    });

    return () => {
      cancelled = true;
      cleanup?.();
    };
  }, [qc, enabled]);
}
