import type { GitProvider } from "./types";

export const PROVIDER_OPTIONS: { value: GitProvider; label: string }[] = [
  { value: "auto", label: "Auto-detect" },
  { value: "github", label: "GitHub" },
  { value: "gitlab", label: "GitLab" },
];

/** Same rule as the backend: github.com -> GitHub, a host containing "gitlab" -> GitLab,
 *  anything else (a self-hosted host with another name) needs an explicit choice. */
export function detectProvider(url: string, explicit: GitProvider = "auto"): "github" | "gitlab" | null {
  if (explicit === "github" || explicit === "gitlab") return explicit;
  const m = url.trim().match(/^(?:[a-z+]+:\/\/)?(?:[^@/\s]+@)?([^/:\s]+)/i);
  const host = m?.[1]?.toLowerCase() ?? "";
  if (!host) return null;
  if (host.includes("gitlab")) return "gitlab";
  if (host.includes("github")) return "github";
  return null;
}

export function providerLabel(p: "github" | "gitlab" | null): string {
  return p === "gitlab" ? "GitLab" : p === "github" ? "GitHub" : "Git host";
}

export function requestWord(p: "github" | "gitlab" | null): string {
  return p === "gitlab" ? "merge request" : "pull request";
}

export function tokenHelp(p: "github" | "gitlab" | null): string {
  return p === "gitlab"
    ? "GitLab personal, group or project access token with the api scope and the Developer role or higher. Works with gitlab.com and self-hosted GitLab."
    : "GitHub fine-grained token: Contents + Pull requests read/write, with the organization that owns the repository as resource owner.";
}

/** Shown under the URL when the host is not recognised and no provider is chosen. */
export function needsProviderChoice(url: string, explicit: GitProvider): boolean {
  return !!url.trim() && explicit === "auto" && detectProvider(url, explicit) === null;
}
