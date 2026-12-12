"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  ArrowLeft,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  Container,
  Eye,
  GitBranch,
  Hand,
  Info,
  ListChecks,
  Loader2,
  Network,
  PartyPopper,
  PlugZap,
  RefreshCw,
  Rocket,
  ShieldCheck,
  Sparkles,
  Trash2,
  Wrench,
  XCircle,
} from "lucide-react";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { ReadinessChecklist } from "@/components/readiness/readiness-checklist";
import { useComposeProjects, useNetwork, useProjects, useSettings, qk } from "@/lib/queries";
import { useJoinNetwork } from "@/lib/mutations";
import { api, errorMessage } from "@/lib/api";
import { POLICY_TEMPLATES, buildRules, suggestHealthUrl, type PolicyTemplateId } from "@/lib/policy-templates";
import { cn } from "@/lib/utils";
import type { GitProvider, Mode, ProjectProfile } from "@/lib/types";
import { PROVIDER_OPTIONS, detectProvider, needsProviderChoice, providerLabel, tokenHelp } from "@/lib/git-provider";
import { projectHref } from "@/lib/routes";

/* ---------------------------------------------------------------- model */

interface Row {
  key: number;
  name: string;
  container: string;
  type: string;
  health: string;
  critical: boolean;
}

const SERVICE_TYPES = ["app", "frontend", "worker", "postgres", "mysql", "mongo", "redis", "qdrant", "proxy", "other"];

const STEPS = [
  { id: "pick", label: "Pick project", title: "Pick a running Compose project", blurb: "AutoOps lists the Docker Compose projects running on this machine." },
  { id: "review", label: "Services", title: "Review the detected services", blurb: "Check what each container is. The type decides what AutoOps may do to it." },
  { id: "connect", label: "Connect", title: "Connect AutoOps to the project's network", blurb: "So it can read container status and probe health URLs." },
  { id: "safety", label: "Safety", title: "Choose how much AutoOps may do alone", blurb: "Start careful. You can change this any time in the project editor." },
  { id: "repo", label: "Repository", title: "Link the code repository (optional)", blurb: "Lets AutoOps open pull requests for bugs that are in your code." },
  { id: "ready", label: "Readiness", title: "Check readiness and try it", blurb: "Everything AutoOps needs, and a harmless test incident." },
] as const;

const NAME_RE = /^[a-z0-9][a-z0-9_.-]*$/i;
const URL_RE = /^https?:\/\/[^\s/]+\/\S+/i;

/* ---------------------------------------------------------------- small pieces */

function Stepper({ step, maxStep, onGo, busy }: { step: number; maxStep: number; onGo: (i: number) => void; busy: boolean }) {
  return (
    <nav aria-label="Progress" className="mb-5">
      {/* phones and small tablets: one line + bar */}
      <div className="md:hidden">
        <div className="flex items-baseline justify-between text-sm">
          <span className="font-medium">{STEPS[step].label}</span>
          <span className="text-xs text-muted-foreground tabular">
            Step {step + 1} of {STEPS.length}
          </span>
        </div>
        <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted" role="progressbar" aria-valuemin={1} aria-valuemax={STEPS.length} aria-valuenow={step + 1}>
          <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${((step + 1) / STEPS.length) * 100}%` }} />
        </div>
      </div>
      <ol className="hidden items-center md:flex">
        {STEPS.map((s, i) => {
          const done = i < step;
          const current = i === step;
          const reachable = i <= maxStep && i < step && !busy;
          return (
            <li key={s.id} className={cn("flex items-center", i < STEPS.length - 1 && "flex-1")} aria-current={current ? "step" : undefined}>
              <button
                type="button"
                disabled={!reachable}
                onClick={() => onGo(i)}
                className={cn("group flex items-center gap-2 rounded-md py-1 pr-2 text-left", reachable && "cursor-pointer hover:text-foreground")}
              >
                <span
                  className={cn(
                    "flex size-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold transition-colors",
                    done && "border-primary bg-primary text-primary-foreground",
                    current && "border-primary bg-primary/10 text-primary ring-2 ring-primary/25",
                    !done && !current && "text-muted-foreground",
                  )}
                >
                  {done ? <Check className="size-3.5" /> : i + 1}
                </span>
                <span className={cn("text-xs font-medium whitespace-nowrap", current ? "text-foreground" : "text-muted-foreground")}>{s.label}</span>
              </button>
              {i < STEPS.length - 1 && <span className={cn("mx-1 h-px flex-1", done ? "bg-primary/60" : "bg-border")} />}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

function Callout({ icon: Icon, tone = "info", children, className }: { icon: typeof Info; tone?: "info" | "success" | "warning"; children: React.ReactNode; className?: string }) {
  return (
    <div
      className={cn(
        "flex items-start gap-2.5 rounded-lg border p-3 text-[13px]",
        tone === "info" && "border-primary/25 bg-primary/[0.06]",
        tone === "success" && "border-success/30 bg-success/[0.07]",
        tone === "warning" && "border-warning/30 bg-warning/[0.07]",
        className,
      )}
    >
      <Icon className={cn("mt-0.5 size-4 shrink-0", tone === "info" && "text-primary", tone === "success" && "text-success", tone === "warning" && "text-warning")} />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

function RuleChips({ rules }: { rules: ProjectProfile["remediation"] }) {
  if (!rules.length) return <p className="text-xs text-muted-foreground">No actions are allowed.</p>;
  return (
    <div className="space-y-2">
      {rules.map((r) => (
        <div key={`${r.action}-${r.approval}`} className="flex flex-wrap items-center gap-1.5">
          <code className="mr-1 font-mono text-[12px]">{r.action}</code>
          {r.targets.map((t) => (
            <span
              key={t}
              className={cn(
                "inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[11px]",
                r.approval === "auto" ? "border-primary/40 bg-primary/10 text-primary" : "border-warning/40 bg-warning/10 text-warning",
              )}
            >
              {r.approval === "auto" ? <Bot className="size-3" /> : <Hand className="size-3" />}
              {t}
            </span>
          ))}
        </div>
      ))}
    </div>
  );
}

const TEMPLATE_ICON = { observe: Eye, safe: Wrench, full: Rocket } as const;

/* ---------------------------------------------------------------- wizard */

export function AddProjectWizard() {
  const router = useRouter();
  const qc = useQueryClient();
  const settings = useSettings();
  const existing = useProjects();
  const compose = useComposeProjects();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const first = useRef(true);

  const [step, setStep] = useState(0);
  const [maxStep, setMaxStep] = useState(0);
  const [composeName, setComposeName] = useState<string | null>(null);
  const [discoveredFor, setDiscoveredFor] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [telemetry, setTelemetry] = useState<ProjectProfile["telemetry"]>({ prometheus: null, logs: "docker" });
  const [template, setTemplate] = useState<PolicyTemplateId>("safe");
  const [mode, setMode] = useState<Mode>("approval");
  const [repoUrl, setRepoUrl] = useState("");
  const [repoBranch, setRepoBranch] = useState("main");
  const [repoProvider, setRepoProvider] = useState<GitProvider>("auto");
  const [repoToken, setRepoToken] = useState("");
  const [created, setCreated] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    headingRef.current?.focus();
  }, [step]);

  const onboarded = useMemo(() => new Set((existing.data ?? []).map((p) => p.compose_project).filter(Boolean)), [existing.data]);
  const takenNames = useMemo(() => new Set((existing.data ?? []).map((p) => p.project)), [existing.data]);

  const go = (i: number) => {
    setError(null);
    setStep(i);
    setMaxStep((m) => Math.max(m, i));
  };

  const profileFor = (tpl: PolicyTemplateId, m: Mode, noRepo = false): ProjectProfile => {
    const services = Object.fromEntries(
      rows.filter((r) => r.name.trim()).map((r) => [r.name.trim(), { container: r.container.trim(), type: r.type, health: r.health.trim() || null, critical: r.critical }]),
    );
    const hasRepo = !noRepo && !!repoUrl.trim();
    return {
      project: name.trim(),
      compose_project: composeName,
      description,
      services,
      telemetry,
      remediation: buildRules(tpl, services, { hasRepo }),
      repository: hasRepo ? { url: repoUrl.trim(), default_branch: repoBranch.trim() || "main", provider: repoProvider, ...(repoToken.trim() ? { token: repoToken.trim() } : {}) } : null,
      enabled: true,
      mode_override: m,
    };
  };

  const persist = useMutation({
    mutationFn: (profile: ProjectProfile) => (created ? api.updateProject(created, profile) : api.createProject(profile)),
    onSuccess: (saved) => {
      setCreated(saved.project);
      qc.invalidateQueries({ queryKey: qk.projects });
      qc.setQueryData(qk.project(saved.project), saved);
      qc.invalidateQueries({ queryKey: ["services"] });
      qc.invalidateQueries({ queryKey: qk.readiness(saved.project) });
      qc.invalidateQueries({ queryKey: qk.network(saved.project) });
    },
  });
  const discover = useMutation({ mutationFn: (c: string) => api.discover(c) });

  /* ---- validation per step */
  const dupes = rows.map((r) => r.name.trim()).filter((n, i, a) => n && a.indexOf(n) !== i);
  const reviewErrors: string[] = [];
  if (!NAME_RE.test(name.trim())) reviewErrors.push("Give the project a name (letters, digits, - _ .).");
  else if (!created && takenNames.has(name.trim())) reviewErrors.push(`A project called "${name.trim()}" already exists. Pick another name.`);
  if (!rows.length) reviewErrors.push("Keep at least one service.");
  if (rows.some((r) => !r.name.trim() || !r.container.trim())) reviewErrors.push("Every service needs a name and a container.");
  if (dupes.length) reviewErrors.push(`Duplicate service name: ${dupes[0]}.`);
  const repoError = repoUrl.trim() && !URL_RE.test(repoUrl.trim()) ? "Enter the full repository URL, for example https://github.com/your-org/your-repo or https://gitlab.com/group/repo." : null;
  const providerGuess = detectProvider(repoUrl, repoProvider);

  const fail = (e: unknown, what: string) => {
    const msg = errorMessage(e);
    setError(`${what}: ${msg}`);
    toast.error(what, { description: msg });
  };

  /* ---- actions */
  const next = () => {
    setError(null);
    if (step === 0) {
      if (!composeName) return;
      if (discoveredFor === composeName) return go(1);
      discover.mutate(composeName, {
        onSuccess: (d) => {
          let n = d.project || composeName;
          for (let i = 2; takenNames.has(n); i++) n = `${d.project || composeName}-${i}`;
          setName(n);
          setDescription(d.description ?? "");
          setTelemetry(d.telemetry);
          setRows(Object.entries(d.services).map(([sn, sp], i) => ({ key: i, name: sn, container: sp.container, type: sp.type, health: sp.health ?? "", critical: !!sp.critical })));
          setDiscoveredFor(composeName);
          go(1);
        },
        onError: (e) => fail(e, "Couldn't read the project from Docker"),
      });
    } else if (step === 1) {
      if (reviewErrors.length) return;
      // Saved now, with the most careful policy (everything needs a click) until you choose one.
      persist.mutate(profileFor(created ? template : "observe", created ? mode : "approval"), {
        onSuccess: (p) => {
          if (!created) toast.success(`${p.project} added`, { description: "Nothing runs automatically until you choose a policy." });
          go(2);
        },
        onError: (e) => fail(e, "Couldn't save the project"),
      });
    } else if (step === 2) {
      go(3);
    } else if (step === 3) {
      persist.mutate(profileFor(template, mode), { onSuccess: () => go(4), onError: (e) => fail(e, "Couldn't save the safety settings") });
    } else if (step === 4) {
      if (repoError) return;
      persist.mutate(profileFor(template, mode), {
        onSuccess: () => {
          setRepoToken("");
          go(5);
        },
        onError: (e) => fail(e, "Couldn't save the repository"),
      });
    }
  };
  const skipRepo = () => {
    setRepoUrl("");
    setRepoToken("");
    // state updates are async: build the profile with the repository cleared
    persist.mutate(profileFor(template, mode, true), { onSuccess: () => go(5), onError: (e) => fail(e, "Couldn't save the project") });
  };
  const finish = () => {
    toast.success(`${created} is being watched`, { description: "Incidents will show up here as they happen." });
    router.push(projectHref(created ?? name));
  };

  const busy = persist.isPending || discover.isPending;
  const nextDisabled = busy || (step === 0 && !composeName) || (step === 1 && reviewErrors.length > 0) || (step === 4 && !!repoError);
  const nextLabel = step === 0 ? "Read services" : step === 1 ? "Save and continue" : step === 3 ? "Save policy" : step === 4 ? (repoUrl.trim() ? "Save repository" : "Continue without a repository") : "Continue";

  return (
    <div className="mx-auto max-w-4xl pb-10">
      <PageHeader
        title="Add a project"
        description="A guided setup for a running Docker Compose project. Your containers and compose files are never edited."
        actions={
          <Button variant="ghost" size="sm" asChild>
            <Link href="/projects/new/manual">Set up manually</Link>
          </Button>
        }
      />
      <Stepper step={step} maxStep={maxStep} onGo={go} busy={busy} />

      <Card className="overflow-hidden">
        <div className="border-b px-5 py-4">
          <p className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
            Step {step + 1} of {STEPS.length}
          </p>
          <h2 ref={headingRef} tabIndex={-1} className="mt-0.5 text-base font-semibold tracking-tight outline-none">
            {STEPS[step].title}
          </h2>
          <p className="mt-0.5 text-sm text-muted-foreground">{STEPS[step].blurb}</p>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (step < 5 && !nextDisabled) next();
          }}
        >
          <div className="space-y-4 p-5">
            {/* ------------------------------------------------ 1 pick */}
            {step === 0 && (
              <>
                {compose.isLoading && (
                  <div className="grid gap-2 sm:grid-cols-2">
                    {Array.from({ length: 4 }).map((_, i) => (
                      <Skeleton key={i} className="h-16" />
                    ))}
                  </div>
                )}
                {compose.error && <ErrorState error={compose.error} />}
                {compose.data && !compose.data.length && (
                  <EmptyState
                    icon={Container}
                    title="No Compose projects are running"
                    description={
                      <>
                        Start your stack with <code className="font-mono">docker compose up -d</code>, then refresh.
                      </>
                    }
                    action={
                      <Button type="button" variant="outline" size="sm" onClick={() => compose.refetch()}>
                        <RefreshCw /> Refresh
                      </Button>
                    }
                  />
                )}
                {!!compose.data?.length && (
                  <>
                    <div role="radiogroup" aria-label="Compose projects" className="grid gap-2 sm:grid-cols-2">
                      {compose.data.map((c) => {
                        const done = onboarded.has(c.name);
                        const selected = composeName === c.name;
                        const locked = !!created && !selected;
                        return (
                          <button
                            key={c.name}
                            type="button"
                            role="radio"
                            aria-checked={selected}
                            disabled={done || locked}
                            onClick={() => setComposeName(c.name)}
                            className={cn(
                              "flex items-center gap-3 rounded-lg border px-3.5 py-3 text-left transition-colors",
                              "hover:bg-muted/50 disabled:cursor-not-allowed disabled:opacity-55 disabled:hover:bg-transparent",
                              selected && "border-primary bg-primary/5 ring-1 ring-primary/40",
                            )}
                          >
                            <div className="flex size-9 shrink-0 items-center justify-center rounded-lg border bg-muted/50">
                              <Container className="size-4 text-muted-foreground" />
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="truncate font-mono text-sm font-medium">{c.name}</div>
                              <div className="text-xs text-muted-foreground tabular">
                                {c.containers} container{c.containers === 1 ? "" : "s"} running
                              </div>
                            </div>
                            {done ? <Badge variant="muted">already added</Badge> : selected ? <CheckCircle2 className="size-4 text-primary" /> : null}
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex items-center justify-between text-xs text-muted-foreground">
                      <span>{created ? "The project is already saved, so the choice is locked." : "Not listed? Only projects with running containers appear."}</span>
                      <Button type="button" variant="ghost" size="sm" onClick={() => compose.refetch()} disabled={compose.isFetching}>
                        <RefreshCw className={cn(compose.isFetching && "animate-spin")} /> Refresh
                      </Button>
                    </div>
                  </>
                )}
              </>
            )}

            {/* ------------------------------------------------ 2 review */}
            {step === 1 && (
              <>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="grid gap-1.5">
                    <Label htmlFor="w-name">Project name</Label>
                    <Input id="w-name" value={name} onChange={(e) => setName(e.target.value)} disabled={!!created} className="font-mono" aria-invalid={!!reviewErrors.length && !NAME_RE.test(name.trim())} />
                    <p className="text-[11px] text-muted-foreground">{created ? "The name is the project's ID and can't change after saving." : "Used in incidents and the API. Can't be changed later."}</p>
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="w-desc">Description</Label>
                    <Textarea id="w-desc" value={description} onChange={(e) => setDescription(e.target.value)} className="min-h-9" placeholder="What this stack does. The agents read it as context." />
                  </div>
                </div>

                <div>
                  <div className="mb-2 flex items-center justify-between">
                    <h3 className="text-sm font-medium">
                      {rows.length} service{rows.length === 1 ? "" : "s"} detected in <code className="font-mono text-[13px]">{composeName}</code>
                    </h3>
                    {rows.some((r) => !r.health.trim() && suggestHealthUrl(r.container, r.type)) && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => setRows(rows.map((r) => (r.health.trim() ? r : { ...r, health: suggestHealthUrl(r.container, r.type) ?? "" })))}
                      >
                        <Sparkles /> Fill suggested health URLs
                      </Button>
                    )}
                  </div>
                  <div className="hidden grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_9rem_minmax(0,1.7fr)_4.5rem_2rem] gap-2 px-1 pb-1 text-xs font-medium text-muted-foreground lg:grid">
                    <span>Service</span>
                    <span>Container</span>
                    <span>Type</span>
                    <span>Health URL</span>
                    <span className="text-center">Critical</span>
                    <span />
                  </div>
                  <ul className="space-y-2">
                    {rows.map((r) => {
                      const sug = !r.health.trim() ? suggestHealthUrl(r.container, r.type) : null;
                      const set = (patch: Partial<Row>) => setRows(rows.map((x) => (x.key === r.key ? { ...x, ...patch } : x)));
                      return (
                        <li key={r.key} className="grid items-start gap-2 rounded-lg border p-2.5 sm:grid-cols-2 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_9rem_minmax(0,1.7fr)_4.5rem_2rem] lg:border-0 lg:p-0">
                          <div className="grid gap-1">
                            <Label className="text-xs lg:sr-only">Service</Label>
                            <Input value={r.name} onChange={(e) => set({ name: e.target.value })} className="h-8 font-mono text-[13px]" aria-label={`Service name for ${r.container}`} />
                          </div>
                          <div className="grid gap-1">
                            <Label className="text-xs lg:sr-only">Container</Label>
                            <Input value={r.container} onChange={(e) => set({ container: e.target.value })} className="h-8 font-mono text-[13px]" aria-label={`Container of ${r.name}`} />
                          </div>
                          <div className="grid gap-1">
                            <Label className="text-xs lg:sr-only">Type</Label>
                            <Select value={r.type} onValueChange={(v) => set({ type: v })}>
                              <SelectTrigger size="sm" className="w-full" aria-label={`Type of ${r.name}`}>
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent>
                                {[...new Set([...SERVICE_TYPES, r.type])].map((t) => (
                                  <SelectItem key={t} value={t}>
                                    {t}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                          </div>
                          <div className="grid min-w-0 gap-1">
                            <Label className="text-xs lg:sr-only">Health URL</Label>
                            <Input value={r.health} onChange={(e) => set({ health: e.target.value })} placeholder="optional" className="h-8 font-mono text-[12px]" aria-label={`Health URL of ${r.name}`} />
                            {sug && (
                              <button type="button" onClick={() => set({ health: sug })} className="truncate text-left font-mono text-[11px] text-primary hover:underline" title="Use the suggested URL">
                                Suggested: {sug}
                              </button>
                            )}
                          </div>
                          <div className="flex items-center gap-2 lg:justify-center lg:pt-1">
                            <Switch checked={r.critical} onCheckedChange={(v) => set({ critical: v })} aria-label={`${r.name} is critical`} />
                            <span className="text-xs text-muted-foreground lg:hidden">Critical</span>
                          </div>
                          <div className="flex justify-end">
                            <Button type="button" variant="ghost" size="icon-sm" onClick={() => setRows(rows.filter((x) => x.key !== r.key))} aria-label={`Leave ${r.name} out`}>
                              <Trash2 className="text-muted-foreground" />
                            </Button>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                  <p className="mt-2 flex items-start gap-1.5 text-[11px] text-muted-foreground">
                    <Info className="mt-0.5 size-3 shrink-0" /> Health URLs are probed from AutoOps every 15 s, so use the address your containers use among themselves (service name, not localhost). Critical services raise incident severity.
                  </p>
                </div>
                {reviewErrors.length > 0 && (
                  <p role="alert" className="text-sm text-critical">
                    {reviewErrors[0]}
                  </p>
                )}
              </>
            )}

            {/* ------------------------------------------------ 3 connect */}
            {step === 2 && created && <ConnectStep project={created} />}

            {/* ------------------------------------------------ 4 safety */}
            {step === 3 && (
              <>
                <div role="radiogroup" aria-label="Policy template" className="grid gap-3 md:grid-cols-3">
                  {POLICY_TEMPLATES.map((t) => {
                    const Icon = TEMPLATE_ICON[t.id];
                    const active = template === t.id;
                    return (
                      <button
                        key={t.id}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        onClick={() => setTemplate(t.id)}
                        className={cn("flex flex-col gap-2 rounded-xl border p-4 text-left transition-all hover:bg-muted/40", active && "border-primary bg-primary/[0.06] ring-1 ring-primary/50")}
                      >
                        <div className="flex items-center gap-2">
                          <span className={cn("flex size-8 items-center justify-center rounded-lg", active ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground")}>
                            <Icon className="size-4" />
                          </span>
                          <span className="font-semibold">{t.title}</span>
                          {t.id === "safe" && <Badge className="ml-auto">Recommended</Badge>}
                        </div>
                        <p className="text-[13px] font-medium">{t.tagline}</p>
                        <ul className="space-y-1 text-xs text-muted-foreground">
                          {t.points.map((p) => (
                            <li key={p} className="flex gap-1.5">
                              <Check className="mt-0.5 size-3 shrink-0 text-muted-foreground/70" /> {p}
                            </li>
                          ))}
                        </ul>
                      </button>
                    );
                  })}
                </div>

                <div className="rounded-lg border p-3.5">
                  <div className="flex flex-wrap items-center gap-3">
                    <div className="min-w-0 flex-1">
                      <h3 className="text-sm font-medium">Mode for this project</h3>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        <strong className="text-foreground/80">Approval</strong>: every fix waits for a click. <strong className="text-foreground/80">Autonomous</strong>: actions the policy marks Auto run by themselves.
                        {template === "observe" && " With Observe only, both behave the same."}
                      </p>
                    </div>
                    <div role="radiogroup" aria-label="Mode for this project" className="inline-flex rounded-lg border bg-muted/50 p-0.5">
                      {(["approval", "autonomous"] as const).map((m) => (
                        <button
                          key={m}
                          type="button"
                          role="radio"
                          aria-checked={mode === m}
                          onClick={() => setMode(m)}
                          className={cn(
                            "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium capitalize transition-colors",
                            mode === m ? (m === "autonomous" ? "bg-primary text-primary-foreground" : "bg-background shadow-sm dark:bg-input/60") : "text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {m === "autonomous" ? <Bot className="size-3.5" /> : <Hand className="size-3.5" />}
                          {m}
                        </button>
                      ))}
                    </div>
                  </div>
                  {settings.data && !settings.data.auto_remediation_enabled && (
                    <p className="mt-2 text-xs text-warning">The global auto-remediation kill switch is off, so nothing runs by itself whatever you choose here.</p>
                  )}
                </div>

                <div>
                  <h3 className="mb-2 flex items-center gap-2 text-sm font-medium">
                    <ShieldCheck className="size-4 text-muted-foreground" /> What this allows
                    <span className="ml-auto flex items-center gap-3 text-[11px] font-normal text-muted-foreground">
                      <span className="flex items-center gap-1">
                        <Bot className="size-3 text-primary" /> runs by itself
                      </span>
                      <span className="flex items-center gap-1">
                        <Hand className="size-3 text-warning" /> asks you first
                      </span>
                    </span>
                  </h3>
                  <div className="rounded-lg border bg-muted/20 p-3">
                    <RuleChips rules={profileFor(template, mode).remediation} />
                  </div>
                  <p className="mt-2 text-[11px] text-muted-foreground">You can fine-tune every action per service later in the project editor.</p>
                </div>
              </>
            )}

            {/* ------------------------------------------------ 5 repo */}
            {step === 4 && (
              <>
                <Callout icon={GitBranch}>
                  When a bug is in <em>your code</em> (not a crash or a full disk), AutoOps can write a fix and open a <strong>pull request</strong> (GitHub) or <strong>merge request</strong> (GitLab). It never pushes to your branch and a human always reviews and merges. Skip this if you only need restarts and rollbacks.
                </Callout>
                <div className="grid gap-3 sm:grid-cols-[1fr_10rem]">
                  <div className="grid gap-1.5">
                    <Label htmlFor="w-repo">Repository URL</Label>
                    <Input id="w-repo" value={repoUrl} onChange={(e) => setRepoUrl(e.target.value)} placeholder="https://github.com/your-org/repo  or  https://gitlab.com/group/repo" className="font-mono text-[13px]" aria-invalid={!!repoError} />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="w-branch">Default branch</Label>
                    <Input id="w-branch" value={repoBranch} onChange={(e) => setRepoBranch(e.target.value)} disabled={!repoUrl.trim()} className="font-mono text-[13px]" />
                  </div>
                </div>
                  <div className="grid gap-1.5 sm:max-w-xs">
                  <Label htmlFor="w-provider">Provider</Label>
                  <select
                  id="w-provider"
                  aria-label="Git provider"
                  value={repoProvider}
                  onChange={(e) => setRepoProvider(e.target.value as GitProvider)}
                  disabled={!repoUrl.trim()}
                  className="h-9 w-full rounded-lg border bg-transparent px-2.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50 dark:bg-input/30"
                >
                  {PROVIDER_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
                  <p className="text-[11px] text-muted-foreground">Detected: {providerLabel(providerGuess)}. Auto-detect knows github.com and any host containing “gitlab”.</p>
                  {needsProviderChoice(repoUrl, repoProvider) && (
                    <p className="text-[11px] text-warning">This host name has neither “github” nor “gitlab” in it: choose the provider (self-hosted installs).</p>
                  )}
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="w-token">{providerLabel(providerGuess)} token</Label>
                  <Input id="w-token" type="password" autoComplete="off" value={repoToken} onChange={(e) => setRepoToken(e.target.value)} disabled={!repoUrl.trim()} placeholder={providerGuess === "gitlab" ? "glpat-…" : "ghp_… or github_pat_…"} className="font-mono text-[13px]" />
                  <p className="text-[11px] text-muted-foreground">
                    Write-only: stored on the AutoOps server and never shown again. {tokenHelp(providerGuess)}
                    {providerGuess === "gitlab" && settings.data?.integrations.gitlab_token_set && " A global GitLab token is already set in Settings; leave this empty to use it."}
                    {providerGuess !== "gitlab" && settings.data?.integrations.github_token_set && " A global GitHub token is already set in Settings; leave this empty to use it."}
                  </p>
                </div>
                {repoError && (
                  <p role="alert" className="text-sm text-critical">
                    {repoError}
                  </p>
                )}
              </>
            )}

            {/* ------------------------------------------------ 6 ready */}
            {step === 5 && created && (
              <>
                <Callout icon={PartyPopper} tone="success">
                  <strong>{created}</strong> is saved and being watched. Fix anything marked below, then send a test incident to see AutoOps diagnose it end to end. The test is harmless: no action is executed.
                </Callout>
                <ReadinessChecklist project={created} showTestButton />
              </>
            )}

            {error && (
              <div role="alert" className="flex items-start gap-2 rounded-lg border border-critical/30 bg-critical/[0.06] p-3 text-sm text-critical">
                <XCircle className="mt-0.5 size-4 shrink-0" /> {error}
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 border-t bg-muted/20 px-5 py-3">
            {step > 0 && (
              <Button type="button" variant="ghost" onClick={() => go(step - 1)} disabled={busy}>
                <ArrowLeft /> Back
              </Button>
            )}
            {step === 0 && (
              <Button type="button" variant="ghost" asChild>
                <Link href="/projects">Cancel</Link>
              </Button>
            )}
            <div className="ml-auto flex items-center gap-2">
              {step === 4 && repoUrl.trim() && (
                <Button type="button" variant="outline" onClick={skipRepo} disabled={busy}>
                  Skip for now
                </Button>
              )}
              {step < 5 ? (
                <Button type="submit" disabled={nextDisabled}>
                  {busy ? <Loader2 className="animate-spin" /> : step === 2 ? <PlugZap /> : step === 3 ? <ShieldCheck /> : step === 4 ? <GitBranch /> : <ListChecks />}
                  {nextLabel}
                  {!busy && <ArrowRight />}
                </Button>
              ) : (
                <Button type="button" onClick={finish}>
                  <Check /> Finish
                </Button>
              )}
            </div>
          </div>
        </form>
      </Card>
    </div>
  );
}

/* ---------------------------------------------------------------- connect step */

function ConnectStep({ project }: { project: string }) {
  const net = useNetwork(project);
  const join = useJoinNetwork();
  const nets = net.data?.networks ?? [];
  const unjoined = nets.filter((n) => !n.joined);
  const standalone = net.data && net.data.self_container === null;
  return (
    <>
      <Callout icon={Network}>
        <p className="font-medium">AutoOps joins your project&apos;s network; your containers are not changed.</p>
        <p className="mt-1 text-muted-foreground">
          To read container status and probe health URLs, AutoOps{net.data?.self_container ? <> (container <code className="font-mono text-foreground/80">{net.data.self_container}</code>)</> : ""} attaches itself to the Docker networks below. Nothing is restarted, installed or reconfigured inside your project, and your compose files stay as they are. You can disconnect at any time.
        </p>
      </Callout>

      {net.isLoading && (
        <div className="space-y-2">
          <Skeleton className="h-16" />
          <Skeleton className="h-16" />
        </div>
      )}
      {net.error && <ErrorState error={net.error} />}
      {standalone && (
        <Callout icon={Info} tone="warning">
          AutoOps is not running inside a container here, so it can&apos;t join Docker networks. It will reach your services through published ports; health URLs on internal names may fail. You can still continue.
        </Callout>
      )}
      {!!nets.length && (
        <ul className="space-y-2" aria-label="Docker networks of this project">
          {nets.map((n) => (
            <li key={n.name} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border px-3.5 py-3">
              <Network className="size-4 text-muted-foreground" />
              <div className="min-w-0 flex-1">
                <div className="truncate font-mono text-sm font-medium">{n.name}</div>
                <div className="mt-1 flex flex-wrap gap-1">
                  {n.containers.map((c) => (
                    <span key={c} className="rounded border bg-muted/40 px-1.5 py-px font-mono text-[10.5px] text-muted-foreground">
                      {c}
                    </span>
                  ))}
                </div>
              </div>
              {n.joined ? (
                <Badge variant="success">
                  <CheckCircle2 /> Connected
                </Badge>
              ) : (
                <Badge variant="warning">Not connected</Badge>
              )}
            </li>
          ))}
        </ul>
      )}
      {net.data && !standalone && (
        <div className="flex flex-wrap items-center gap-3">
          {unjoined.length > 0 ? (
            <Button type="button" onClick={() => join.mutate(project)} disabled={join.isPending}>
              {join.isPending ? <Loader2 className="animate-spin" /> : <PlugZap />} Connect AutoOps to {unjoined.length === 1 ? "this network" : `these ${unjoined.length} networks`}
            </Button>
          ) : (
            <Callout icon={CheckCircle2} tone="success" className="w-full">
              AutoOps is connected to {nets.length} network{nets.length === 1 ? "" : "s"}. You can continue.
            </Callout>
          )}
          {unjoined.length > 0 && <span className="text-xs text-muted-foreground">You can also continue now; the readiness step will remind you.</span>}
        </div>
      )}
    </>
  );
}
