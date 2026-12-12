"use client";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { AlertTriangle, ArrowUpRight, Bot, CheckCircle2, ChevronDown, Cpu, Gem, Loader2, BrainCircuit, XCircle, Zap } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SecretField } from "@/components/settings/secret-field";
import { ModelPicker } from "@/components/settings/model-picker";
import { api, errorMessage } from "@/lib/api";
import { useModels } from "@/lib/queries";
import { PRESETS, PROVIDER_META, PROVIDER_ORDER, ROLES, ROLE_INFO, SUGGESTED_EMBED, SUGGESTED_MODELS, embedNote, modelFor, roleWarning, routeEmbed, routeRole, type KeyMap } from "@/lib/llm-providers";
import { cn } from "@/lib/utils";
import type { LlmRole, LlmTestResult, ProviderId, Settings } from "@/lib/types";

const ICON: Record<ProviderId, typeof Bot> = { openai: Cpu, anthropic: BrainCircuit, gemini: Gem };

/** key drafts: undefined = keep, "" = clear, text = replace (written by the user this session) */
export type KeyDrafts = Partial<Record<ProviderId, string>>;

export function keyMap(llm: Settings["llm"], drafts: KeyDrafts): KeyMap {
  const has = (p: ProviderId) => {
    const d = drafts[p];
    if (d !== undefined) return d.trim() !== "";
    return !!(p === "openai" ? llm.api_key_set : llm.providers?.[p]?.api_key_set);
  };
  return { openai: has("openai"), anthropic: has("anthropic"), gemini: has("gemini") };
}

/* ------------------------------------------------------------------ provider cards */

function ProviderCard({ provider, llm, draft, onDraft, onBaseUrl, answeringRoles, dirty }: { provider: ProviderId; llm: Settings["llm"]; draft: string | undefined; onDraft: (v: string | undefined) => void; onBaseUrl: (v: string) => void; answeringRoles: LlmRole[]; dirty: boolean }) {
  const meta = PROVIDER_META[provider];
  const Icon = ICON[provider];
  const info = llm.providers?.[provider];
  const isSet = provider === "openai" ? llm.api_key_set : !!info?.api_key_set;
  const source = provider === "openai" ? llm.api_key_source : info?.api_key_source;
  const baseUrl = provider === "openai" ? llm.base_url : info?.base_url;
  const [result, setResult] = useState<LlmTestResult | null>(null);
  const test = useMutation({
    mutationFn: () => api.testLlm({ provider }),
    onSuccess: (r) => {
      setResult(r);
      if (r.ok) toast.success(`${meta.label} reachable · ${r.model}`, { description: `${r.latency_ms} ms round-trip` });
      else toast.error(`${meta.label} test failed`, { description: r.error });
    },
    onError: (e) => toast.error(`${meta.label} test failed`, { description: errorMessage(e) }),
  });
  const unsavedKey = draft !== undefined;
  return (
    <div data-testid={`provider-${provider}`} className={cn("flex flex-col gap-3 rounded-xl border p-4", answeringRoles.length > 0 && "border-primary/40 bg-primary/[0.04]")}>
      <div className="flex items-start gap-2.5">
        <span className={cn("flex size-8 shrink-0 items-center justify-center rounded-lg", isSet || unsavedKey ? "bg-primary/15 text-primary" : "bg-muted text-muted-foreground")}>
          <Icon className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold">{meta.label}</h3>
          <p className="truncate font-mono text-[11px] text-muted-foreground">{baseUrl ? baseUrl : meta.host}</p>
        </div>
        {answeringRoles.length > 0 ? (
          <Badge variant="default" className="shrink-0">
            Answers: {answeringRoles.join(", ")}
          </Badge>
        ) : isSet || unsavedKey ? (
          <Badge variant="muted" className="shrink-0">
            Standby
          </Badge>
        ) : (
          <Badge variant="muted" className="shrink-0">
            No key
          </Badge>
        )}
      </div>

      <div>
        <Label htmlFor={`key-${provider}`} className="mb-1.5 block text-xs">
          {meta.label} API key
        </Label>
        <SecretField id={`key-${provider}`} isSet={isSet} source={source} value={draft} onChange={onDraft} placeholder={meta.keyHint} />
        <a href={meta.keyUrl} target="_blank" rel="noreferrer" className="mt-1.5 inline-flex items-center gap-0.5 text-[11px] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline">
          Get a key <ArrowUpRight className="size-3" />
        </a>
      </div>

      <details className="group text-xs">
        <summary className="flex cursor-pointer list-none items-center gap-1 text-muted-foreground hover:text-foreground">
          <ChevronDown className="size-3 transition-transform group-open:rotate-180" /> Custom endpoint {provider === "openai" ? "(OpenAI-compatible gateway)" : "(proxy / gateway)"}
        </summary>
        <div className="mt-2">
          <Input
            aria-label={`${meta.label} base URL`}
            value={baseUrl ?? ""}
            onChange={(e) => onBaseUrl(e.target.value)}
            placeholder={`https://${meta.host}`}
            className="h-8 font-mono text-[12px]"
          />
          <p className="mt-1 text-[11px] text-muted-foreground">Leave empty to use {meta.host}. Only for a corporate gateway or proxy.</p>
        </div>
      </details>

      <div className="mt-auto flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={() => test.mutate()} disabled={test.isPending || (!isSet && !unsavedKey) || unsavedKey || dirty} title={unsavedKey || dirty ? "Save first: the test uses the saved settings" : undefined}>
          {test.isPending ? <Loader2 className="animate-spin" /> : <Zap />} Test connection
        </Button>
        {(unsavedKey || dirty) && (isSet || unsavedKey) && <span className="text-[11px] text-muted-foreground">Save to test</span>}
      </div>
      {result && (
        <div data-testid={`test-${provider}`} className="space-y-1.5 text-xs">
          {result.ok ? (
            <p className="flex items-center gap-1.5 text-success">
              <CheckCircle2 className="size-3.5 shrink-0" /> Works · {result.model} · {result.latency_ms} ms
            </p>
          ) : (
            <p className="flex items-start gap-1.5 text-critical">
              <XCircle className="mt-0.5 size-3.5 shrink-0" /> <span className="break-words">{result.error ?? "Failed"}</span>
            </p>
          )}
          {result.ok && result.models && result.models.length > 0 && (
            <p className="text-muted-foreground">
              <span className="font-medium text-foreground">{result.models.length} models</span> available to this key:{" "}
              {result.models
                .slice(0, 6)
                .map((m) => m)
                .join(", ")}
              {result.models.length > 6 ? ", …" : ""}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

export function ProviderCards({ llm, drafts, onDraft, onBaseUrl, dirty }: { llm: Settings["llm"]; drafts: KeyDrafts; onDraft: (p: ProviderId, v: string | undefined) => void; onBaseUrl: (p: ProviderId, v: string) => void; dirty: boolean }) {
  const keys = keyMap(llm, drafts);
  const roles = llm.roles;
  return (
    <div className="grid gap-3 p-5 lg:grid-cols-3">
      {PROVIDER_ORDER.map((p) => (
        <ProviderCard
          key={p}
          provider={p}
          llm={llm}
          draft={drafts[p]}
          onDraft={(v) => onDraft(p, v)}
          onBaseUrl={(v) => onBaseUrl(p, v)}
          dirty={dirty}
          answeringRoles={roles ? ROLES.filter((r) => routeRole(roles[r].provider, keys) === p) : []}
        />
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ which model does what */

function ProviderSelect({ value, onChange, label, keys }: { value: ProviderId; onChange: (p: ProviderId) => void; label: string; keys: KeyMap }) {
  return (
    <Select value={value} onValueChange={(v) => onChange(v as ProviderId)}>
      <SelectTrigger size="sm" className="w-44" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {PROVIDER_ORDER.map((p) => (
          <SelectItem key={p} value={p}>
            {PROVIDER_META[p].short}
            {!keys[p] ? " (no key)" : ""}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function RoleRow({ role, llm, keys, onChange }: { role: LlmRole; llm: Settings["llm"]; keys: KeyMap; onChange: (provider: ProviderId, model: string) => void }) {
  const cfg = llm.roles![role];
  const eff = routeRole(cfg.provider, keys);
  const warn = roleWarning(cfg.provider, keys, eff);
  const listed = useModels(cfg.provider, keys[cfg.provider] && llm.mode !== "off");
  const chat = (listed.data ?? []).map((m) => m.id).filter((m) => !m.includes("embed"));
  const models = chat.length ? chat : SUGGESTED_MODELS[cfg.provider];
  const preset = PRESETS[cfg.provider][role];
  return (
    <tr className="border-b align-top last:border-0" data-testid={`role-${role}`}>
      <td className="w-[28%] px-5 py-3.5">
        <div className="text-sm font-medium">{ROLE_INFO[role].title}</div>
        <p className="mt-0.5 text-xs text-muted-foreground">{ROLE_INFO[role].text}</p>
      </td>
      <td className="px-3 py-3.5">
        <ProviderSelect label={`${ROLE_INFO[role].title} provider`} value={cfg.provider} keys={keys} onChange={(p) => onChange(p, PRESETS[p][role])} />
      </td>
      <td className="px-3 py-3.5">
        <ModelPicker id={`model-${role}`} value={cfg.model} onChange={(m) => onChange(cfg.provider, m)} models={models} />
        {cfg.model !== preset && (
          <button type="button" className="mt-1 text-[11px] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline" onClick={() => onChange(cfg.provider, preset)}>
            Use recommended: {preset}
          </button>
        )}
      </td>
      <td className="w-[26%] px-5 py-3.5 text-xs">
        {llm.mode === "off" ? (
          <span className="text-muted-foreground">Off: rule-based</span>
        ) : eff ? (
          <div>
            <span className="font-medium">
              {PROVIDER_META[eff].short} · <span className="font-mono">{modelFor(role, cfg, eff)}</span>
            </span>
            {warn && (
              <p className="mt-1 flex items-start gap-1 text-warning">
                <AlertTriangle className="mt-0.5 size-3 shrink-0" /> {warn}
              </p>
            )}
          </div>
        ) : (
          <span className="flex items-start gap-1 text-warning">
            <AlertTriangle className="mt-0.5 size-3 shrink-0" /> {warn ?? "Rule-based: add a key above."}
          </span>
        )}
      </td>
    </tr>
  );
}

export function RoleTable({ llm, keys, onRole, onEmbed }: { llm: Settings["llm"]; keys: KeyMap; onRole: (role: LlmRole, provider: ProviderId, model: string) => void; onEmbed: (provider: ProviderId, model: string) => void }) {
  const embed = llm.embed!;
  const eff = routeEmbed(embed.provider, keys);
  const note = embedNote(embed.provider, keys, eff);
  const listed = useModels(embed.provider, keys[embed.provider] && llm.mode !== "off" && PROVIDER_META[embed.provider].embeddings);
  const embedModels = (listed.data ?? []).map((m) => m.id).filter((m) => m.includes("embed"));
  const models = embedModels.length ? embedModels : SUGGESTED_EMBED[embed.provider];
  const preset = PRESETS[embed.provider].embed;
  return (
    <div className="overflow-x-auto" data-testid="role-table">
      <table className="w-full min-w-[760px] text-left">
        <thead>
          <tr className="border-b text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
            <th className="px-5 py-2.5">Job</th>
            <th className="px-3 py-2.5">Provider</th>
            <th className="px-3 py-2.5">Model</th>
            <th className="px-5 py-2.5">Answers now</th>
          </tr>
        </thead>
        <tbody>
          {ROLES.map((r) => (
            <RoleRow key={r} role={r} llm={llm} keys={keys} onChange={(p, m) => onRole(r, p, m)} />
          ))}
          <tr className="align-top" data-testid="role-embed">
            <td className="w-[28%] px-5 py-3.5">
              <div className="text-sm font-medium">Embeddings</div>
              <p className="mt-0.5 text-xs text-muted-foreground">Finds similar past incidents (postmortem search). Claude has no embeddings, so Gemini, OpenAI or local hashing is used.</p>
            </td>
            <td className="px-3 py-3.5">
              <ProviderSelect label="Embeddings provider" value={embed.provider} keys={keys} onChange={(p) => onEmbed(p, PRESETS[p].embed ?? embed.model)} />
            </td>
            <td className="px-3 py-3.5">
              {PROVIDER_META[embed.provider].embeddings ? (
                <>
                  <ModelPicker id="model-embed" value={embed.model} onChange={(m) => onEmbed(embed.provider, m)} models={models} />
                  {preset && embed.model !== preset && (
                    <button type="button" className="mt-1 text-[11px] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline" onClick={() => onEmbed(embed.provider, preset)}>
                      Use recommended: {preset}
                    </button>
                  )}
                </>
              ) : (
                <span className="text-xs text-muted-foreground">No embeddings API at {PROVIDER_META[embed.provider].short}</span>
              )}
            </td>
            <td className="w-[26%] px-5 py-3.5 text-xs">
              {llm.mode === "off" ? (
                <span className="text-muted-foreground">Local hashing (nothing leaves)</span>
              ) : eff ? (
                <span className="font-medium">
                  {PROVIDER_META[eff].short} · <span className="font-mono">{eff === embed.provider ? embed.model : PRESETS[eff].embed}</span>
                </span>
              ) : (
                <span className="text-muted-foreground">Local hashing (nothing leaves)</span>
              )}
              {note && <p className="mt-1 text-muted-foreground">{note}</p>}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}
