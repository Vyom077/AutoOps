"use client";
import { useMemo, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  Bot,
  Hand,
  ShieldAlert,
  Gauge,
  Cpu,
  Plug,
  CheckCircle2,
  XCircle,
  Loader2,
  Save,
  Undo2,
  MessageSquare,
  GitPullRequest,
  GitMerge,
  Zap,
  Eye,
  Ban,
  Sparkles,
  Server,
  ShieldCheck,
  ArrowUpRight,
} from "lucide-react";
import Link from "next/link";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Slider } from "@/components/ui/slider";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/empty-state";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EgressBanner } from "@/components/privacy/egress-banner";
import { SecretField } from "@/components/settings/secret-field";
import { ModelPicker } from "@/components/settings/model-picker";
import { ProviderCards, RoleTable, keyMap, type KeyDrafts } from "@/components/settings/llm-providers";
import { useEgress, useModels, useSettings } from "@/lib/queries";
import { useSaveSettings } from "@/lib/mutations";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { LlmMode, LlmRole, LlmTestResult, Mode, ProviderId, Settings, SettingsUpdate } from "@/lib/types";

/* ---------------------------------------------------------------- building blocks */

function Section({ id, icon: Icon, title, description, children, className }: { id?: string; icon: typeof Bot; title: string; description?: string; children: React.ReactNode; className?: string }) {
  return (
    <Card id={id} className={cn("scroll-mt-20", className)}>
      <div className="flex items-start gap-3 border-b px-5 py-3.5">
        <Icon className="mt-0.5 size-4 text-muted-foreground" />
        <div>
          <h2 className="text-sm font-semibold">{title}</h2>
          {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
        </div>
      </div>
      <div className="divide-y">{children}</div>
    </Card>
  );
}

function Row({ label, hint, htmlFor, children }: { label: string; hint?: React.ReactNode; htmlFor?: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-3 px-5 py-4 md:flex-row md:items-center md:gap-8">
      <div className="md:w-[42%]">
        <Label htmlFor={htmlFor}>{label}</Label>
        {hint && <p className="mt-1 text-xs text-muted-foreground">{hint}</p>}
      </div>
      <div className="flex-1">{children}</div>
    </div>
  );
}

function NumberSlider({ id, value, onChange, min, max, step = 1, unit }: { id: string; value: number; onChange: (v: number) => void; min: number; max: number; step?: number; unit: string }) {
  return (
    <div className="flex items-center gap-4">
      <Slider value={[Math.min(max, Math.max(min, value))]} min={min} max={max} step={step} onValueChange={([v]) => onChange(v)} className="flex-1" aria-label={id} />
      <div className="relative w-28">
        <Input id={id} type="number" min={min} value={value} onChange={(e) => onChange(Number(e.target.value))} className="h-8 pr-12 text-right font-mono text-[13px]" />
        <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-[11px] text-muted-foreground">{unit}</span>
      </div>
    </div>
  );
}

function ModeCard({ mode, current, onSelect }: { mode: Mode; current: Mode; onSelect: () => void }) {
  const auto = mode === "autonomous";
  const active = mode === current;
  const Icon = auto ? Bot : mode === "observe" ? Eye : Hand;
  return (
    <button
      type="button"
      role="radio"
      aria-checked={active}
      onClick={onSelect}
      className={cn(
        "flex flex-1 flex-col gap-2 rounded-xl border p-4 text-left transition-all hover:bg-muted/40",
        active && (auto ? "border-primary bg-primary/[0.07] ring-1 ring-primary/50" : "border-foreground/30 bg-muted/40 ring-1 ring-foreground/20"),
      )}
    >
      <div className="flex items-center gap-2">
        <div className={cn("flex size-8 items-center justify-center rounded-lg", active ? (auto ? "bg-primary text-primary-foreground" : "bg-foreground text-background") : "bg-muted text-muted-foreground")}>
          <Icon className="size-4" />
        </div>
        <span className="font-semibold capitalize">{mode}</span>
        <span className={cn("ml-auto flex size-4 items-center justify-center rounded-full border", active && (auto ? "border-primary bg-primary" : "border-foreground bg-foreground"))}>
          {active && <span className="size-1.5 rounded-full bg-background" />}
        </span>
      </div>
      <p className="text-xs text-muted-foreground">
        {auto
          ? "Low-risk fixes that policy marks Auto run immediately. High-risk and Human-approval actions still ask. Code fixes always open a PR."
          : mode === "observe"
            ? "Watches and proposes, never acts. Incidents are investigated and a plan is shown, but nothing is executed and nothing waits for approval. Safest way to start."
            : "AutoOps investigates and proposes, then waits for one click on every action. Nothing changes without you."}
      </p>
    </button>
  );
}

const LLM_MODES: { mode: LlmMode; title: string; icon: typeof Bot; text: string }[] = [
  { mode: "auto", title: "Auto", icon: Sparkles, text: "Use the hosted providers you add keys for; with no key, stay rule-based." },
  { mode: "off", title: "Off", icon: Ban, text: "Rule-based diagnosis. Nothing leaves your network." },
  { mode: "openai", title: "Hosted", icon: Cpu, text: "Redacted excerpts go to the providers you add: OpenAI, Anthropic (Claude) or Google Gemini." },
  { mode: "local", title: "Local model", icon: Server, text: "A model server inside your network (vLLM, Ollama, LM Studio…)." },
];

function LlmModePicker({ value, onChange }: { value: LlmMode; onChange: (m: LlmMode) => void }) {
  return (
    <div role="radiogroup" aria-label="AI mode" className="grid gap-3 p-5 sm:grid-cols-2 xl:grid-cols-4">
      {LLM_MODES.map((m) => {
        const active = m.mode === value;
        return (
          <button
            key={m.mode}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(m.mode)}
            className={cn("flex flex-col gap-1.5 rounded-xl border p-3.5 text-left transition-all hover:bg-muted/40", active && "border-primary bg-primary/[0.07] ring-1 ring-primary/50")}
          >
            <div className="flex items-center gap-2">
              <span className={cn("flex size-7 items-center justify-center rounded-lg", active ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground")}>
                <m.icon className="size-3.5" />
              </span>
              <span className="text-sm font-semibold">{m.title}</span>
              <span className={cn("ml-auto flex size-4 items-center justify-center rounded-full border", active && "border-primary bg-primary")}>{active && <span className="size-1.5 rounded-full bg-background" />}</span>
            </div>
            <p className="text-xs text-muted-foreground">{m.text}</p>
          </button>
        );
      })}
    </div>
  );
}

function PrivacyCard() {
  const { data } = useEgress();
  return (
    <Section id="privacy" icon={ShieldCheck} title="Data & privacy" description="What leaves your network, where it goes and what gets redacted.">
      <div className="space-y-3 p-5">
        {data ? <EgressBanner egress={data} /> : <Skeleton className="h-20 rounded-xl" />}
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="outline" size="sm" asChild>
            <Link href="/privacy">
              Open Data &amp; privacy <ArrowUpRight />
            </Link>
          </Button>
          {data && (
            <span className="text-xs text-muted-foreground tabular">
              {data.totals_24h.calls} outbound call{data.totals_24h.calls === 1 ? "" : "s"} in the last 24 h · {data.totals_24h.redactions} item{data.totals_24h.redactions === 1 ? "" : "s"} redacted
            </span>
          )}
        </div>
      </div>
    </Section>
  );
}

/* ---------------------------------------------------------------- editor */

type Secrets = { api_key?: string; anthropic_api_key?: string; gemini_api_key?: string; slack_webhook?: string; github_token?: string; gitlab_token?: string };

function SettingsEditor({ initial }: { initial: Settings }) {
  const [s, setS] = useState<Settings>(initial);
  const [secrets, setSecrets] = useState<Secrets>({});
  const [test, setTest] = useState<LlmTestResult | null>(null);
  const models = useModels();
  const save = useSaveSettings();
  const modelIds = (models.data ?? []).map((m) => m.id);
  const chatModels = modelIds.filter((m) => !m.includes("embedding"));
  const embedModels = modelIds.filter((m) => m.includes("embedding"));

  const dirty = useMemo(() => JSON.stringify(s) !== JSON.stringify(initial) || Object.values(secrets).some((v) => v !== undefined), [s, initial, secrets]);
  const set = <K extends keyof Settings>(k: K, v: Settings[K]) => setS({ ...s, [k]: v });
  const setLlm = <K extends keyof Settings["llm"]>(k: K, v: Settings["llm"][K]) => setS({ ...s, llm: { ...s.llm, [k]: v } });
  const hosted = s.llm.mode === "auto" || s.llm.mode === "openai";
  const drafts: KeyDrafts = { openai: secrets.api_key, anthropic: secrets.anthropic_api_key, gemini: secrets.gemini_api_key };
  const keys = keyMap(s.llm, drafts);
  const setDraft = (p: ProviderId, v: string | undefined) => setSecrets({ ...secrets, ...(p === "openai" ? { api_key: v } : p === "anthropic" ? { anthropic_api_key: v } : { gemini_api_key: v }) });
  const setBaseUrl = (p: ProviderId, v: string) =>
    p === "openai" ? setLlm("base_url", v) : setS({ ...s, llm: { ...s.llm, providers: { ...s.llm.providers!, [p]: { ...s.llm.providers![p], base_url: v } } } });
  const setRole = (role: LlmRole, provider: ProviderId, model: string) =>
    setS({ ...s, llm: { ...s.llm, roles: { ...s.llm.roles!, [role]: { ...s.llm.roles![role], provider, model } }, [`model_${role}`]: model } });
  const setEmbed = (provider: ProviderId, model: string) => setS({ ...s, llm: { ...s.llm, embed: { ...s.llm.embed!, provider, model }, embed_model: model } });

  const testLlm = useMutation({
    mutationFn: api.testLlm,
    onSuccess: (r) => {
      setTest(r);
      if (r.ok) toast.success(`LLM reachable · ${r.model}`, { description: `${r.latency_ms} ms round-trip` });
      else toast.error("LLM test failed", { description: r.error });
    },
    onError: (e) => toast.error("LLM test failed", { description: errorMessage(e) }),
  });

  const localMissingUrl = s.llm.mode === "local" && !(s.llm.base_url ?? "").trim();
  const submit = () => {
    // Settings PUT semantics: full shape; secrets only when touched (omit = keep, "" = clear).
    // pasted keys often carry spaces / newlines: trim; a whitespace-only value is ignored (keeps the stored one)
    const tr = (v: string | undefined) => (v === undefined || v === "" ? v : v.trim() || undefined);
    const sec = {
      api_key: tr(secrets.api_key),
      anthropic_api_key: tr(secrets.anthropic_api_key),
      gemini_api_key: tr(secrets.gemini_api_key),
      slack_webhook: tr(secrets.slack_webhook),
      github_token: tr(secrets.github_token),
      gitlab_token: tr(secrets.gitlab_token),
    };
    // the multi-provider view is read-only output: send back only what can be written
    const { providers: outProviders, roles: outRoles, embed: outEmbed, ...llmFlat } = s.llm;
    const url = (v: string | null | undefined) => v?.trim() || null;
    const providers: NonNullable<SettingsUpdate["llm"]["providers"]> = { openai: { base_url: url(s.llm.base_url) } };
    for (const p of ["anthropic", "gemini"] as const) {
      const key = p === "anthropic" ? sec.anthropic_api_key : sec.gemini_api_key;
      providers[p] = { base_url: url(outProviders?.[p]?.base_url), ...(key !== undefined ? { api_key: key } : {}) };
    }
    const body: SettingsUpdate = {
      ...s,
      llm: {
        ...llmFlat,
        base_url: url(s.llm.base_url),
        ...(sec.api_key !== undefined ? { api_key: sec.api_key } : {}),
        ...(outProviders ? { providers } : {}),
        ...(outRoles ? { roles: Object.fromEntries(Object.entries(outRoles).map(([r, v]) => [r, { provider: v.provider, model: v.model }])) } : {}),
        ...(outEmbed ? { embed: { provider: outEmbed.provider, model: outEmbed.model } } : {}),
      },
      integrations: {
        ...s.integrations,
        slack_channel: s.integrations.slack_channel?.trim() || null,
        ...(sec.slack_webhook !== undefined ? { slack_webhook: sec.slack_webhook } : {}),
        ...(sec.github_token !== undefined ? { github_token: sec.github_token } : {}),
        ...(sec.gitlab_token !== undefined ? { gitlab_token: sec.gitlab_token } : {}),
      },
    };
    save.mutate(body, { onSuccess: () => toast.success("Settings saved") });
  };

  return (
    <div className="space-y-4 pb-20">
      <Section icon={Gauge} title="Operating mode" description="How much AutoOps may do on its own. Also switchable from the top bar.">
        <div role="radiogroup" className="flex flex-col gap-3 p-5 md:flex-row">
          <ModeCard mode="observe" current={s.mode} onSelect={() => set("mode", "observe")} />
          <ModeCard mode="approval" current={s.mode} onSelect={() => set("mode", "approval")} />
          <ModeCard mode="autonomous" current={s.mode} onSelect={() => set("mode", "autonomous")} />
        </div>
        <Row
          label="Auto-remediation"
          htmlFor="kill"
          hint={
            <>
              Master kill switch. When off, <strong>nothing</strong> runs automatically, regardless of mode or policy.
            </>
          }
        >
          <div className={cn("flex items-center gap-3 rounded-lg border p-3", !s.auto_remediation_enabled && "border-critical/50 bg-critical/[0.06]")}>
            <Switch id="kill" checked={s.auto_remediation_enabled} onCheckedChange={(v) => set("auto_remediation_enabled", v)} />
            <span className="text-sm font-medium">{s.auto_remediation_enabled ? "Enabled" : "Disabled — every action needs a human"}</span>
            {!s.auto_remediation_enabled && <ShieldAlert className="ml-auto size-4 text-critical" />}
          </div>
        </Row>
      </Section>

      <Section icon={ShieldAlert} title="Safety & investigation" description="Guardrails for autonomous actions and how much context the agents gather.">
        <Row label="Max auto actions per hour" htmlFor="maxa" hint="Rate limit across all projects. Beyond this, actions wait for approval.">
          <NumberSlider id="maxa" value={s.max_auto_actions_per_hour} onChange={(v) => set("max_auto_actions_per_hour", v)} min={0} max={60} unit="/hour" />
        </Row>
        <Row label="Verification timeout" htmlFor="vt" hint="How long the verifier waits for recovery before escalating.">
          <NumberSlider id="vt" value={s.verification_timeout_seconds} onChange={(v) => set("verification_timeout_seconds", v)} min={10} max={900} step={10} unit="sec" />
        </Row>
        <Row label="Log lines per investigation" htmlFor="ll" hint="Tail size the Logs agent reads from each container.">
          <NumberSlider id="ll" value={s.investigation_log_lines} onChange={(v) => set("investigation_log_lines", v)} min={50} max={5000} step={50} unit="lines" />
        </Row>
        <Row label="Dedupe window" htmlFor="dw" hint="Repeated alerts for the same project/service/alert within this window join the open incident.">
          <NumberSlider id="dw" value={s.dedupe_window_minutes} onChange={(v) => set("dedupe_window_minutes", v)} min={1} max={240} unit="min" />
        </Row>
      </Section>

      <Section id="llm" icon={Cpu} title="LLM & AI mode" description="Choose where diagnosis runs. Add a key for OpenAI, Anthropic (Claude) or Google Gemini, and pick a model for each job; any model id can be typed.">
        <LlmModePicker value={s.llm.mode} onChange={(m) => setS({ ...s, llm: { ...s.llm, mode: m, ...(m === "local" && s.llm.mode !== "local" ? { api: "chat" as const } : {}) } })} />
        {s.llm.mode === "off" && (
          <div className="mx-5 mb-4 flex items-start gap-2 rounded-lg border border-success/30 bg-success/[0.07] p-3 text-[13px]">
            <ShieldCheck className="mt-0.5 size-4 shrink-0 text-success" />
            <span>
              <strong>Nothing leaves your network.</strong> Investigations use built-in rules on this server. Code-fix pull requests need a model, so they are unavailable in this mode.
            </span>
          </div>
        )}
        {s.llm.mode === "local" && (
          <>
            <Row label="Base URL" htmlFor="baseurl" hint="OpenAI-compatible server inside your network, for example http://ollama:11434/v1.">
              <Input id="baseurl" value={s.llm.base_url ?? ""} onChange={(e) => setLlm("base_url", e.target.value)} placeholder="http://llm.internal:8000/v1" className="h-8 font-mono text-[13px]" aria-invalid={localMissingUrl} />
              {localMissingUrl && <p className="mt-1 text-[11px] text-critical">Enter the URL of your local model server.</p>}
            </Row>
            <Row label="API style" hint="Most local servers speak chat-completions. Use responses only if yours supports the Responses API.">
              <Select value={s.llm.api} onValueChange={(v) => setLlm("api", v as "responses" | "chat")}>
                <SelectTrigger size="sm" className="w-56" aria-label="API style">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="chat">chat (chat-completions)</SelectItem>
                  <SelectItem value="responses">responses</SelectItem>
                </SelectContent>
              </Select>
            </Row>
          </>
        )}
        {s.llm.mode !== "off" && (
          <Row label="Redact secrets and personal data" htmlFor="redact" hint="Removes API keys, tokens, passwords, emails and card numbers before anything is sent to the model or Slack. Strongly recommended.">
            <div className={cn("flex items-center gap-3 rounded-lg border p-3", !s.llm.redact && "border-critical/50 bg-critical/[0.06]")}>
              <Switch id="redact" checked={s.llm.redact} onCheckedChange={(v) => setLlm("redact", v)} />
              <span className="text-sm font-medium">{s.llm.redact ? "On" : "Off: raw text will be sent"}</span>
              {!s.llm.redact && <ShieldAlert className="ml-auto size-4 text-critical" />}
            </div>
          </Row>
        )}
        {hosted && (
          <>
            <ProviderCards llm={s.llm} drafts={drafts} onDraft={setDraft} onBaseUrl={setBaseUrl} dirty={dirty} />
            {!Object.values(keys).some(Boolean) && (
              <div className="mx-5 mb-4 flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/[0.07] p-3 text-[13px]">
                <ShieldAlert className="mt-0.5 size-4 shrink-0 text-warning" />
                <span>No key yet: AutoOps stays rule-based until you add one. Any one provider is enough.</span>
              </div>
            )}
            <div className="border-t">
              <div className="px-5 pt-4 pb-2">
                <h3 className="text-sm font-semibold">Which model does what</h3>
                <p className="text-xs text-muted-foreground">Each job can use a different provider and model. A job whose provider has no key is answered by the next provider that has one.</p>
              </div>
              {s.llm.roles && s.llm.embed ? <RoleTable llm={s.llm} keys={keys} onRole={setRole} onEmbed={setEmbed} /> : null}
            </div>
          </>
        )}
        {s.llm.mode === "local" && (
          <>
            <Row label="API key" htmlFor="apikey" hint="Only if your local server requires one. Write-only.">
              <SecretField id="apikey" isSet={s.llm.api_key_set} source={s.llm.api_key_source} value={secrets.api_key} onChange={(v) => setSecrets({ ...secrets, api_key: v })} placeholder="sk-…" />
            </Row>
            <Row label="Fast model" htmlFor="mf" hint="Triage and investigator agents.">
              <ModelPicker id="mf" value={s.llm.model_fast} onChange={(v) => setRole("fast", s.llm.roles?.fast.provider ?? "openai", v)} models={chatModels} />
            </Row>
            <Row label="Reasoning model" htmlFor="mr" hint="Root cause analysis and remediation planning.">
              <ModelPicker id="mr" value={s.llm.model_reasoning} onChange={(v) => setRole("reasoning", s.llm.roles?.reasoning.provider ?? "openai", v)} models={chatModels} />
            </Row>
            <Row label="Code model" htmlFor="mc" hint="Generates code-fix pull requests.">
              <ModelPicker id="mc" value={s.llm.model_code} onChange={(v) => setRole("code", s.llm.roles?.code.provider ?? "openai", v)} models={chatModels} />
            </Row>
            <Row label="Embedding model" htmlFor="me" hint="Postmortem embeddings in Qdrant. Changing it requires re-embedding.">
              <ModelPicker id="me" value={s.llm.embed_model} onChange={(v) => setEmbed(s.llm.embed?.provider ?? "openai", v)} models={embedModels.length ? embedModels : modelIds} />
            </Row>
          </>
        )}
        {s.llm.mode !== "off" && (
          <Row label="Temperature" htmlFor="temp" hint="Lower is more deterministic. 0–0.3 recommended for ops. Applies to OpenAI and local models; Claude and Gemini use their own defaults.">
            <div className="flex items-center gap-4">
              <Slider value={[s.llm.temperature]} min={0} max={2} step={0.05} onValueChange={([v]) => setLlm("temperature", Math.round(v * 100) / 100)} className="flex-1" aria-label="Temperature" />
              <Input id="temp" type="number" step={0.05} min={0} max={2} value={s.llm.temperature} onChange={(e) => setLlm("temperature", Number(e.target.value))} className="h-8 w-28 text-right font-mono text-[13px]" />
            </div>
          </Row>
        )}
        <Row label={hosted ? "Quick check" : "Connection"} hint={dirty ? "Tests the saved configuration — save first to test your changes." : s.llm.mode === "off" ? "Nothing to connect to in Off mode." : hosted ? "Sends a tiny request through the provider behind the fast model. Each provider card above has its own Test connection." : "Sends a tiny request with the saved settings and fast model."}>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" size="sm" onClick={() => testLlm.mutate()} disabled={testLlm.isPending}>
              {testLlm.isPending ? <Loader2 className="animate-spin" /> : <Zap />} Test connection
            </Button>
            {test &&
              (test.ok ? (
                <span className="flex items-center gap-1.5 text-xs text-success">
                  <CheckCircle2 className="size-3.5" /> {test.model} · {test.latency_ms} ms
                </span>
              ) : (
                <span className="flex items-center gap-1.5 text-xs text-critical">
                  <XCircle className="size-3.5" /> {test.error ?? "Failed"}
                </span>
              ))}
          </div>
        </Row>
      </Section>

      <PrivacyCard />

      <Section icon={Plug} title="Integrations">
        <Row
          label="Slack webhook"
          htmlFor="slack"
          hint={
            <span className="inline-flex items-center gap-1">
              <MessageSquare className="size-3" /> Incident, approval and resolution notifications.
            </span>
          }
        >
          <SecretField id="slack" isSet={s.integrations.slack_webhook_set} value={secrets.slack_webhook} onChange={(v) => setSecrets({ ...secrets, slack_webhook: v })} placeholder="https://hooks.slack.com/services/…" />
        </Row>
        <Row label="Slack channel" htmlFor="chan">
          <Input id="chan" value={s.integrations.slack_channel ?? ""} onChange={(e) => setS({ ...s, integrations: { ...s.integrations, slack_channel: e.target.value } })} placeholder="#incidents" className="h-8 max-w-64 font-mono text-[13px]" />
        </Row>
        <Row
          label="GitHub token"
          htmlFor="gh"
          hint={
            <span className="inline-flex items-center gap-1">
              <GitPullRequest className="size-3" /> Lets the code agent open pull requests. Fine-grained token: Contents + Pull requests read/write, resource owner = your organization.
            </span>
          }
        >
          <SecretField id="gh" isSet={s.integrations.github_token_set} source={s.integrations.github_token_source} value={secrets.github_token} onChange={(v) => setSecrets({ ...secrets, github_token: v })} placeholder="ghp_… or github_pat_…" />
        </Row>
        <Row
          label="GitLab token"
          htmlFor="gl"
          hint={
            <span className="inline-flex items-center gap-1">
              <GitMerge className="size-3" /> Lets the code agent open merge requests. Needs the <code>api</code> scope and the Developer role or higher. Works with gitlab.com and self-hosted GitLab.
            </span>
          }
        >
          <SecretField id="gl" isSet={s.integrations.gitlab_token_set} source={s.integrations.gitlab_token_source} value={secrets.gitlab_token} onChange={(v) => setSecrets({ ...secrets, gitlab_token: v })} placeholder="glpat-…" />
        </Row>
      </Section>

      <div className={cn("fixed right-0 bottom-0 left-0 z-20 border-t bg-background/90 backdrop-blur-md transition-transform md:left-[60px] lg:left-[232px]", dirty ? "translate-y-0" : "pointer-events-none translate-y-full opacity-0")}>
        <div className="mx-auto flex max-w-[1520px] items-center gap-3 px-4 py-3 lg:px-6">
          <span className="size-2 rounded-full bg-warning" />
          <span className="text-sm">Unsaved changes</span>
          {s.mode !== initial.mode && <Badge variant={s.mode === "autonomous" ? "default" : "muted"}>mode → {s.mode}</Badge>}
          {s.llm.mode !== initial.llm.mode && <Badge variant={s.llm.mode === "off" ? "success" : "muted"}>AI → {s.llm.mode}</Badge>}
          <div className="ml-auto flex gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setS(initial);
                setSecrets({});
              }}
            >
              <Undo2 /> Discard
            </Button>
            <Button size="sm" onClick={submit} disabled={save.isPending || localMissingUrl}>
              {save.isPending ? <Loader2 className="animate-spin" /> : <Save />} Save settings
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const { data, isLoading, error } = useSettings();
  return (
    <div>
      <PageHeader title="Settings" description="Global configuration. Stored in the AutoOps database; overrides environment variables." />
      {error ? (
        <ErrorState error={error} />
      ) : isLoading || !data ? (
        <div className="space-y-4">
          <Skeleton className="h-56 rounded-xl" />
          <Skeleton className="h-72 rounded-xl" />
        </div>
      ) : (
        <SettingsEditor key={JSON.stringify(data)} initial={data} />
      )}
    </div>
  );
}
