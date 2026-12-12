/** The dashboard's copy of the backend's provider presets and routing (autoops/llm/providers.py).
 *  The settings page uses it to warn live, before saving; the mock backend uses it to behave
 *  like the real one. The real API's `roles[*].effective_*` fields stay the source of truth. */
import type { LlmRole, ProviderId } from "./types";

export const PROVIDER_ORDER: ProviderId[] = ["openai", "anthropic", "gemini"];
export const ROLES: LlmRole[] = ["fast", "reasoning", "code"];

export const PROVIDER_META: Record<ProviderId, { label: string; short: string; host: string; keyUrl: string; embeddings: boolean; keyHint: string }> = {
  openai: { label: "OpenAI", short: "OpenAI", host: "api.openai.com", keyUrl: "https://platform.openai.com/api-keys", embeddings: true, keyHint: "sk-…" },
  anthropic: { label: "Anthropic (Claude)", short: "Claude", host: "api.anthropic.com", keyUrl: "https://platform.claude.com/settings/keys", embeddings: false, keyHint: "sk-ant-…" },
  gemini: { label: "Google Gemini", short: "Gemini", host: "generativelanguage.googleapis.com", keyUrl: "https://aistudio.google.com/apikey", embeddings: true, keyHint: "AIza…" },
};

export const PRESETS: Record<ProviderId, Record<LlmRole, string> & { embed: string | null }> = {
  openai: { fast: "gpt-6-luna", reasoning: "gpt-6-luna", code: "gpt-6-sol", embed: "text-embedding-3-small" },
  anthropic: { fast: "claude-haiku-5-5", reasoning: "claude-sonnet-5-5", code: "claude-opus-5-5", embed: null },
  gemini: { fast: "gemini-3.5-flash-lite", reasoning: "gemini-3.8-flash", code: "gemini-3.1-pro-preview", embed: "gemini-embedding-2" },
};

export const SUGGESTED_MODELS: Record<ProviderId, string[]> = {
  openai: ["gpt-6-sol", "gpt-6-luna"],
  anthropic: ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1"],
  gemini: ["gemini-3.1-pro-preview", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
};
export const SUGGESTED_EMBED: Record<ProviderId, string[]> = {
  openai: ["text-embedding-3-small", "text-embedding-3-large"],
  anthropic: [],
  gemini: ["gemini-embedding-2", "gemini-embedding-001"],
};

export const ROLE_INFO: Record<LlmRole, { title: string; text: string }> = {
  fast: { title: "Fast model", text: "Short summaries and postmortem drafts. Cheap and quick is best." },
  reasoning: { title: "Reasoning model", text: "Root-cause analysis and choosing the fix. Use a strong thinking model." },
  code: { title: "Code model", text: "Writes the code fix for a pull / merge request. Use your best coding model." },
};

export type KeyMap = Record<ProviderId, boolean>;

/** Is `model` a well-known id of ANOTHER provider (a gpt id on the Claude route)? */
function foreign(model: string, provider: ProviderId, table: Record<ProviderId, string[]>): boolean {
  return PROVIDER_ORDER.some((p) => p !== provider && table[p].includes(model));
}

/** The provider that really answers a role: the chosen one when it has a key, otherwise the next
 *  provider that does; null = rule-based. */
export function routeRole(wanted: ProviderId, keys: KeyMap): ProviderId | null {
  return [wanted, ...PROVIDER_ORDER.filter((p) => p !== wanted)].find((p) => keys[p]) ?? null;
}

export function modelFor(role: LlmRole, chosen: { provider: ProviderId; model: string }, answering: ProviderId): string {
  if (chosen.provider === answering && chosen.model && !foreign(chosen.model, answering, SUGGESTED_MODELS)) return chosen.model;
  return PRESETS[answering][role];
}

/** Embeddings: the chosen provider when it can embed and has a key, else another that can. */
export function routeEmbed(wanted: ProviderId, keys: KeyMap): ProviderId | null {
  return [wanted, ...PROVIDER_ORDER.filter((p) => p !== wanted)].find((p) => PROVIDER_META[p].embeddings && keys[p]) ?? null;
}

export function embedNote(wanted: ProviderId, keys: KeyMap, effective: ProviderId | null): string {
  if (effective === wanted) return "";
  if (effective) return `${PROVIDER_META[wanted].label} is not usable for embeddings here; using ${PROVIDER_META[effective].label} instead.`;
  const why = !PROVIDER_META[wanted].embeddings ? `${PROVIDER_META[wanted].label} has no embeddings API` : `no ${PROVIDER_META[wanted].label} key`;
  return `${why}: postmortem search uses local hashing (no data leaves).`;
}

export function roleWarning(wanted: ProviderId, keys: KeyMap, answering: ProviderId | null): string | null {
  if (keys[wanted]) return null;
  const label = PROVIDER_META[wanted].label;
  return answering ? `No ${label} key: ${PROVIDER_META[answering].label} answers instead.` : `No ${label} key, and no provider has one: the rule-based path is used.`;
}
