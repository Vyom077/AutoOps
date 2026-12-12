"use client";
import { useSyncExternalStore } from "react";
import { getConfig } from "./config";

export type DataSource = "probing" | "live" | "mock";

let source: DataSource = "probing";
let reason = "";
let probe: Promise<"live" | "mock"> | null = null;
const listeners = new Set<() => void>();

function set(s: DataSource, why: string) {
  source = s;
  reason = why;
  listeners.forEach((l) => l());
}

/** Decides once per page load whether we talk to the real API or the in-browser mock. */
export function resolveSource(): Promise<"live" | "mock"> {
  if (probe) return probe;
  const { mock, apiUrl } = getConfig();
  if (mock === "on") {
    set("mock", "NEXT_PUBLIC_AUTOOPS_MOCK is enabled");
    probe = Promise.resolve("mock");
    return probe;
  }
  probe = (async () => {
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 3500);
      const res = await fetch(`${apiUrl}/health`, { signal: ctrl.signal, cache: "no-store", credentials: "include" });
      clearTimeout(t);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      set("live", `Connected to ${apiUrl}`);
      return "live" as const;
    } catch (e) {
      if (mock === "off") {
        set("live", `API unreachable at ${apiUrl}`);
        return "live" as const;
      }
      set("mock", `API unreachable at ${apiUrl} (${e instanceof Error ? e.message : "error"}) — showing demo data`);
      return "mock" as const;
    }
  })();
  return probe;
}

export function getSource() {
  return { source, reason };
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}

export function useDataSource() {
  const s = useSyncExternalStore(subscribe, () => source, () => "probing" as DataSource);
  return { source: s, reason };
}
