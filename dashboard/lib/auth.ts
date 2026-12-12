"use client";
/**
 * Session state. `GET /auth/me` is the single source of truth: auth_enabled=false means there is
 * no login at all; authenticated=false sends the user to /login (the shell does the redirect).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { markDeliberateLogout } from "./auth-events";
import type { AuthMe } from "./types";

export const AUTH_KEY = ["auth", "me"] as const;

export type AuthStatus =
  | "loading" // /auth/me not answered yet
  | "open" // auth disabled: no login needed
  | "authed"
  | "anon" // login required
  | "unknown"; // API unreachable: let pages show their own errors

export function useAuth() {
  const q = useQuery({ queryKey: AUTH_KEY, queryFn: api.me, retry: 0, staleTime: 60_000, refetchOnWindowFocus: true });
  let status: AuthStatus = "loading";
  if (q.data) status = !q.data.auth_enabled ? "open" : q.data.authenticated ? "authed" : "anon";
  else if (q.isError) status = "unknown";
  return { status, me: q.data, authEnabled: q.data?.auth_enabled ?? false, ready: status === "open" || status === "authed" || status === "unknown" };
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (password: string) => api.login(password),
    onSuccess: () => {
      qc.setQueryData<AuthMe>(AUTH_KEY, { authenticated: true, auth_enabled: true });
      // everything fetched while signed out is stale
      qc.invalidateQueries({ predicate: (query) => query.queryKey[0] !== "auth" });
    },
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => {
      markDeliberateLogout();
      return api.logout();
    },
    onSettled: () => {
      qc.removeQueries({ predicate: (query) => query.queryKey[0] !== "auth" });
      qc.setQueryData<AuthMe>(AUTH_KEY, { authenticated: false, auth_enabled: true });
    },
  });
}
