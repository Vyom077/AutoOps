"use client";
import { useSyncExternalStore } from "react";

/** A shared ticking clock (one interval for the whole app). */
const listeners = new Set<() => void>();
let current = 0;
let timer: ReturnType<typeof setInterval> | null = null;

function subscribe(l: () => void) {
  listeners.add(l);
  if (!timer) {
    current = Date.now();
    timer = setInterval(() => {
      current = Date.now();
      listeners.forEach((fn) => fn());
    }, 1000);
  }
  return () => {
    listeners.delete(l);
    if (!listeners.size && timer) {
      clearInterval(timer);
      timer = null;
    }
  };
}

function snapshot() {
  return current || (current = Date.now());
}

/** Current time in ms, re-rendering every second. Returns 0 during SSR. */
export function useNow(): number {
  return useSyncExternalStore(subscribe, snapshot, () => 0);
}
