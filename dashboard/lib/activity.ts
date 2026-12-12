"use client";
import { useSyncExternalStore } from "react";
import type { LiveEvent } from "./types";
import { incidentHref, postmortemHref } from "@/lib/routes";

export interface ActivityItem {
  id: string;
  at: number;
  kind: "incident" | "step" | "action" | "rca" | "postmortem" | "service";
  tone: "critical" | "warning" | "info" | "success" | "neutral" | "primary";
  title: string;
  detail?: string;
  href?: string;
}

const MAX = 60;
let items: ActivityItem[] = [];
const listeners = new Set<() => void>();
let n = 0;

function push(item: Omit<ActivityItem, "id" | "at">) {
  items = [{ ...item, id: `a${++n}`, at: Date.now() }, ...items].slice(0, MAX);
  listeners.forEach((l) => l());
}

const svcState = new Map<string, string>();

/** Turns a live event into a human-readable activity line (or ignores noise). */
export function recordActivity(ev: LiveEvent) {
  switch (ev.type) {
    case "incident.created":
      push({
        kind: "incident",
        tone: ev.data.severity === "critical" ? "critical" : ev.data.severity === "warning" ? "warning" : "info",
        title: `New incident: ${ev.data.title}`,
        detail: `${ev.data.project ?? "—"}/${ev.data.service ?? "—"} · ${ev.data.alert_name}`,
        href: incidentHref(ev.data.id),
      });
      break;
    case "incident.updated":
      if (ev.data.status === "resolved")
        push({ kind: "incident", tone: "success", title: `Resolved: ${ev.data.title}`, detail: ev.data.resolved_by ? `by ${ev.data.resolved_by}` : undefined, href: incidentHref(ev.data.id) });
      else if (ev.data.status === "awaiting_approval")
        push({ kind: "incident", tone: "warning", title: `Approval needed: ${ev.data.title}`, href: incidentHref(ev.data.id) });
      else if (ev.data.status === "escalated")
        push({ kind: "incident", tone: "critical", title: `Escalated: ${ev.data.title}`, href: incidentHref(ev.data.id) });
      break;
    case "step.updated":
      if (ev.data.status === "running")
        push({ kind: "step", tone: "primary", title: `${cap(ev.data.agent)} agent: ${ev.data.title}`, href: incidentHref(ev.data.incident_id) });
      else if (ev.data.status === "failed")
        push({ kind: "step", tone: "critical", title: `${cap(ev.data.agent)} agent failed`, detail: ev.data.title, href: incidentHref(ev.data.incident_id) });
      break;
    case "action.updated": {
      const a = ev.data;
      const label = `${a.action} → ${a.target}`;
      if (a.status === "succeeded") push({ kind: "action", tone: "success", title: `Executed ${label}`, detail: a.result ?? undefined, href: incidentHref(a.incident_id) });
      else if (a.status === "failed") push({ kind: "action", tone: "critical", title: `Action failed: ${label}`, detail: a.result ?? undefined, href: incidentHref(a.incident_id) });
      else if (a.status === "approved") push({ kind: "action", tone: "info", title: `Approved ${label}`, detail: a.decided_by ? `by ${a.decided_by}` : undefined, href: incidentHref(a.incident_id) });
      else if (a.status === "rejected") push({ kind: "action", tone: "neutral", title: `Rejected ${label}`, href: incidentHref(a.incident_id) });
      break;
    }
    case "rca.ready":
      push({ kind: "rca", tone: "primary", title: `Root cause found (${Math.round(ev.data.rca.confidence * 100)}%)`, detail: ev.data.rca.root_cause, href: incidentHref(ev.data.incident_id) });
      break;
    case "postmortem.created":
      push({ kind: "postmortem", tone: "info", title: `Postmortem written: ${ev.data.title}`, href: postmortemHref(ev.data.id) });
      break;
    case "service.health": {
      const s = ev.data;
      const key = `${s.project}/${s.service}`;
      const sig = `${s.state}:${s.health}`;
      const prev = svcState.get(key);
      svcState.set(key, sig);
      if (prev && prev !== sig) {
        const bad = s.state !== "running" || s.health === "unhealthy";
        push({ kind: "service", tone: bad ? "critical" : "success", title: `${key} is ${s.state}${s.health !== "none" ? ` · ${s.health}` : ""}`, href: `/services?project=${s.project}` });
      }
      break;
    }
  }
}

function cap(s: string) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}

const empty: ActivityItem[] = [];
export function useActivity(): ActivityItem[] {
  return useSyncExternalStore(subscribe, () => items, () => empty);
}
