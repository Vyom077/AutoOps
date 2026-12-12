"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ChevronLeft, Plus, Trash2, Bot, Hand, Minus, Info, Save, Undo2, GitBranch, Activity, Boxes, ShieldCheck, Settings2, Rocket } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Tip } from "@/components/ui/tooltip";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from "@/components/ui/alert-dialog";
import { RiskBadge } from "@/components/status";
import { useCatalog, useSettings, qk } from "@/lib/queries";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Approval, DeployConfig, GitProvider, Mode, ProjectProfile, RemediationRule } from "@/lib/types";
import { DeploySettings, defaultDeploy } from "./deploy-settings";
import { PROVIDER_OPTIONS, detectProvider, needsProviderChoice, providerLabel, tokenHelp } from "@/lib/git-provider";
import { projectHref } from "@/lib/routes";

interface ServiceRow {
  key: number;
  name: string;
  container: string;
  type: string;
  health: string;
  critical: boolean;
}

type Cell = Approval | "off";

const SERVICE_TYPES = ["app", "frontend", "worker", "postgres", "mysql", "mongo", "redis", "qdrant", "proxy", "other"];

export function emptyProfile(): ProjectProfile {
  return {
    project: "",
    compose_project: "",
    description: "",
    services: {},
    telemetry: { prometheus: "http://prometheus:9090", logs: "docker" },
    remediation: [],
    repository: null,
    enabled: true,
    mode_override: null,
  };
}

function toRows(p: ProjectProfile): ServiceRow[] {
  return Object.entries(p.services).map(([name, s], i) => ({
    key: i,
    name,
    container: s.container,
    type: s.type,
    health: s.health ?? "",
    critical: !!s.critical,
  }));
}

function toMatrix(rules: RemediationRule[]): Record<string, Cell> {
  const m: Record<string, Cell> = {};
  for (const r of rules) for (const t of r.targets) m[`${r.action}::${t}`] = r.approval;
  return m;
}

function fromMatrix(m: Record<string, Cell>, actions: string[], services: string[]): RemediationRule[] {
  const out: RemediationRule[] = [];
  for (const action of actions) {
    for (const approval of ["auto", "human"] as Approval[]) {
      const targets = services.filter((s) => m[`${action}::${s}`] === approval);
      if (targets.length) out.push({ action, targets, approval });
    }
  }
  return out;
}

function Section({ id, icon: Icon, title, description, children, actions }: { id?: string; icon: typeof Boxes; title: string; description?: string; children: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <Card id={id} className="scroll-mt-20">
      <div className="flex items-start gap-3 border-b px-4 py-3">
        <Icon className="mt-0.5 size-4 text-muted-foreground" />
        <div className="flex-1">
          <h2 className="text-sm font-semibold">{title}</h2>
          {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
        </div>
        {actions}
      </div>
      <div className="p-4">{children}</div>
    </Card>
  );
}

function PolicyCell({ value, onChange, risk }: { value: Cell; onChange: (v: Cell) => void; risk?: string }) {
  const next: Record<Cell, Cell> = { off: "auto", auto: "human", human: "off" };
  return (
    <Tip content={value === "off" ? "Not allowed — click to allow (auto)" : value === "auto" ? "Runs automatically in autonomous mode — click for human approval" : "Always waits for a human — click to disallow"}>
      <button
        type="button"
        onClick={() => onChange(next[value])}
        className={cn(
          "flex h-7 w-full min-w-[78px] items-center justify-center gap-1 rounded-md border text-[11px] font-medium transition-colors",
          value === "off" && "border-dashed text-muted-foreground/60 hover:bg-muted/50 hover:text-muted-foreground",
          value === "auto" && "border-primary/40 bg-primary/12 text-primary hover:bg-primary/20",
          value === "human" && "border-warning/40 bg-warning/12 text-warning hover:bg-warning/20",
          value === "auto" && risk === "high" && "ring-1 ring-critical/50",
        )}
      >
        {value === "off" ? <Minus className="size-3" /> : value === "auto" ? <Bot className="size-3" /> : <Hand className="size-3" />}
        {value === "off" ? "off" : value === "auto" ? "Auto" : "Human"}
      </button>
    </Tip>
  );
}

export function ProjectEditor({ initial, isNew, afterHeader }: { initial: ProjectProfile; isNew: boolean; afterHeader?: React.ReactNode }) {
  const router = useRouter();
  const qc = useQueryClient();
  const catalog = useCatalog();
  const settings = useSettings();

  const [name, setName] = useState(initial.project);
  const [compose, setCompose] = useState(initial.compose_project ?? "");
  const [description, setDescription] = useState(initial.description);
  const [enabled, setEnabled] = useState(initial.enabled);
  const [modeOverride, setModeOverride] = useState<Mode | "inherit">(initial.mode_override ?? "inherit");
  const [rows, setRows] = useState<ServiceRow[]>(() => toRows(initial));
  const [matrix, setMatrix] = useState<Record<string, Cell>>(() => toMatrix(initial.remediation));
  const [prometheus, setPrometheus] = useState(initial.telemetry.prometheus ?? "");
  const [logs, setLogs] = useState(initial.telemetry.logs);
  const [repoUrl, setRepoUrl] = useState(initial.repository?.url ?? "");
  const [repoBranch, setRepoBranch] = useState(initial.repository?.default_branch ?? "main");
  const [repoProvider, setRepoProvider] = useState<GitProvider>(initial.repository?.provider ?? "auto");
  const [repoToken, setRepoToken] = useState<string | undefined>(undefined); // write-only: undefined keeps, "" clears
  const [nextKey, setNextKey] = useState(rows.length + 1);
  // deploy settings per service row (keyed like `rows`); the webhook token is write-only
  const [deploys, setDeploys] = useState<Record<number, DeployConfig>>(() => Object.fromEntries(Object.values(initial.services).map((s, i) => [i, s.deploy ?? defaultDeploy()])));
  // ?service=api#deploy (the link from an incident) highlights that service's deploy settings
  const [focusService] = useState<string | null>(() => (typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("service")));

  const serviceNames = rows.map((r) => r.name.trim()).filter(Boolean);
  const actions = useMemo(() => {
    const fromCatalog = (catalog.data ?? []).map((c) => c.action);
    const extra = initial.remediation.map((r) => r.action).filter((a) => !fromCatalog.includes(a));
    return [...fromCatalog, ...new Set(extra)];
  }, [catalog.data, initial.remediation]);
  const riskOf = (a: string) => catalog.data?.find((c) => c.action === a)?.risk;

  const profile: ProjectProfile = useMemo(
    () => ({
      project: name.trim(),
      compose_project: compose.trim() || null,
      description,
      services: Object.fromEntries(
        rows
          .filter((r) => r.name.trim())
          .map((r) => {
            const d = deploys[r.key];
            const had = !!initial.services[r.name.trim()]?.deploy;
            return [r.name.trim(), { container: r.container.trim(), type: r.type, health: r.health.trim() || null, critical: r.critical, ...(d && (d.method !== "none" || had) ? { deploy: d } : {}) }];
          }),
      ),
      telemetry: { prometheus: prometheus.trim() || null, logs },
      remediation: fromMatrix(matrix, actions.length ? actions : [...new Set(initial.remediation.map((r) => r.action))], serviceNames),
      repository: repoUrl.trim()
        ? {
            url: repoUrl.trim(),
            default_branch: repoBranch.trim() || "main",
            provider: repoProvider,
            ...(initial.repository?.token_set !== undefined ? { token_set: initial.repository.token_set } : {}),
            ...(repoToken !== undefined ? { token: repoToken.trim() } : {}),
          }
        : null,
      enabled,
      mode_override: modeOverride === "inherit" ? null : modeOverride,
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [name, compose, description, rows, deploys, prometheus, logs, matrix, actions, repoUrl, repoBranch, repoProvider, repoToken, enabled, modeOverride],
  );

  const baseline = useMemo(() => JSON.stringify(isNew ? null : initial), [initial, isNew]);
  const dirty = isNew || JSON.stringify(profile) !== baseline;

  const errors: string[] = [];
  if (!/^[a-z0-9][a-z0-9_.-]*$/i.test(profile.project)) errors.push("Project name is required (letters, digits, - _ .)");
  if (!rows.length) errors.push("Add at least one service");
  const dupes = serviceNames.filter((n, i) => serviceNames.indexOf(n) !== i);
  if (dupes.length) errors.push(`Duplicate service name: ${dupes[0]}`);
  if (rows.some((r) => r.name.trim() && !r.container.trim())) errors.push("Every service needs a container name");

  const save = useMutation({
    mutationFn: () => (isNew ? api.createProject(profile) : api.updateProject(initial.project, profile)),
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: qk.projects });
      qc.setQueryData(qk.project(p.project), p);
      qc.invalidateQueries({ queryKey: ["services"] });
      qc.invalidateQueries({ queryKey: ["deploy-plan"] });
      toast.success(isNew ? `Project ${p.project} onboarded` : "Project saved");
      if (isNew) router.push(projectHref(p.project));
    },
    onError: (e) => toast.error("Couldn't save project", { description: errorMessage(e) }),
  });
  const del = useMutation({
    mutationFn: () => api.deleteProject(initial.project),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.projects });
      toast.success(`Project ${initial.project} deleted`);
      router.push("/projects");
    },
    onError: (e) => toast.error("Delete failed", { description: errorMessage(e) }),
  });

  const updateRow = (key: number, patch: Partial<ServiceRow>) => {
    const old = rows.find((r) => r.key === key);
    setRows(rows.map((r) => (r.key === key ? { ...r, ...patch } : r)));
    // keep policy cells attached to a renamed service
    if (old && patch.name !== undefined && patch.name !== old.name) {
      const m: Record<string, Cell> = {};
      for (const [k, v] of Object.entries(matrix)) {
        const [a, s] = k.split("::");
        m[s === old.name ? `${a}::${patch.name}` : k] = v;
      }
      setMatrix(m);
    }
  };
  const discard = () => {
    setName(initial.project);
    setCompose(initial.compose_project ?? "");
    setDescription(initial.description);
    setEnabled(initial.enabled);
    setModeOverride(initial.mode_override ?? "inherit");
    setRows(toRows(initial));
    setMatrix(toMatrix(initial.remediation));
    setPrometheus(initial.telemetry.prometheus ?? "");
    setLogs(initial.telemetry.logs);
    setRepoUrl(initial.repository?.url ?? "");
    setRepoBranch(initial.repository?.default_branch ?? "main");
    setRepoProvider(initial.repository?.provider ?? "auto");
    setRepoToken(undefined);
    setDeploys(Object.fromEntries(Object.values(initial.services).map((s, i) => [i, s.deploy ?? defaultDeploy()])));
  };
  const globalMode = settings.data?.mode;

  return (
    <div className="space-y-4 pb-20">
      <Link href="/projects" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
        <ChevronLeft className="size-3.5" /> Projects
      </Link>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">{isNew ? "Onboard a project" : initial.project}</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {isNew ? (
              <>
                Manual setup for experts. Prefer the guided flow? <Link href="/projects/new" className="text-primary hover:underline">Use the Add project wizard</Link>.
              </>
            ) : (
              "Profile, services and remediation allowlist. Changes apply to the next incident."
            )}
          </p>
        </div>
        {!isNew && (
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button variant="outline" size="sm" className="text-destructive hover:text-destructive">
                <Trash2 /> Delete project
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>Delete {initial.project}?</AlertDialogTitle>
                <AlertDialogDescription>AutoOps stops monitoring it and forgets its policy. Containers are not touched. Past incidents are kept.</AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>Cancel</AlertDialogCancel>
                <AlertDialogAction variant="destructive" onClick={() => del.mutate()}>
                  Delete project
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        )}
      </div>

      {afterHeader}

      <Section id="general" icon={Settings2} title="General">
        <div className="grid gap-4 md:grid-cols-2">
          <div className="grid gap-1.5">
            <Label htmlFor="p-name">Project name</Label>
            <Input id="p-name" value={name} onChange={(e) => setName(e.target.value)} disabled={!isNew} placeholder="my-shop" className="font-mono" />
            {!isNew && <p className="text-[11px] text-muted-foreground">The name is the project&apos;s ID and can&apos;t be changed.</p>}
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="p-compose">Compose project</Label>
            <Input id="p-compose" value={compose} onChange={(e) => setCompose(e.target.value)} placeholder="com.docker.compose.project label" className="font-mono" />
          </div>
          <div className="grid gap-1.5 md:col-span-2">
            <Label htmlFor="p-desc">Description</Label>
            <Textarea id="p-desc" value={description} onChange={(e) => setDescription(e.target.value)} className="min-h-14" placeholder="What this stack is. The agents read this as context." />
          </div>
          <div className="flex items-center justify-between gap-4 rounded-lg border p-3">
            <div>
              <Label htmlFor="p-enabled">Monitoring</Label>
              <p className="mt-1 text-xs text-muted-foreground">When off, alerts for this project are recorded but not investigated.</p>
            </div>
            <Switch id="p-enabled" checked={enabled} onCheckedChange={setEnabled} />
          </div>
          <div className="flex flex-col gap-2 rounded-lg border p-3">
            <div>
              <Label>Mode for this project</Label>
              <p className="mt-1 text-xs text-muted-foreground">Override the global mode{globalMode ? ` (currently ${globalMode})` : ""}.</p>
            </div>
            <div className="inline-flex w-fit rounded-lg border bg-muted/50 p-0.5">
              {(["inherit", "observe", "approval", "autonomous"] as const).map((m) => (
                <button
                  key={m}
                  title={m === "observe" ? "Watches and proposes, never acts" : m === "approval" ? "Every action waits for a click" : m === "autonomous" ? "Low-risk allowlisted actions run automatically" : "Use the global mode"}
                  type="button"
                  onClick={() => setModeOverride(m)}
                  className={cn(
                    "rounded-md px-3 py-1 text-xs font-medium capitalize transition-colors",
                    modeOverride === m ? (m === "autonomous" ? "bg-primary text-primary-foreground" : "bg-background shadow-sm dark:bg-input/60") : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {m === "inherit" ? `Inherit${globalMode ? ` (${globalMode})` : ""}` : m}
                </button>
              ))}
            </div>
          </div>
        </div>
      </Section>

      <Section
        id="services"
        icon={Boxes}
        title="Services"
        description="Map each Compose service to its container. Critical services raise incident severity."
        actions={
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setRows([...rows, { key: nextKey, name: "", container: "", type: "app", health: "", critical: false }]);
              setNextKey(nextKey + 1);
            }}
          >
            <Plus /> Add service
          </Button>
        }
      >
        <div className="overflow-x-auto scrollbar-thin">
          <table className="w-full min-w-[720px] text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th className="pb-2 font-medium">Service</th>
                <th className="pb-2 font-medium">Container</th>
                <th className="pb-2 font-medium">Type</th>
                <th className="pb-2 font-medium">Health URL</th>
                <th className="pb-2 text-center font-medium">Critical</th>
                <th className="w-8 pb-2"></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.key} className="align-middle">
                  <td className="py-1 pr-2">
                    <Input value={r.name} onChange={(e) => updateRow(r.key, { name: e.target.value })} placeholder="api" className="h-8 font-mono text-[13px]" aria-label="Service name" />
                  </td>
                  <td className="py-1 pr-2">
                    <Input value={r.container} onChange={(e) => updateRow(r.key, { container: e.target.value })} placeholder="myproj-api-1" className="h-8 font-mono text-[13px]" aria-label="Container" />
                  </td>
                  <td className="py-1 pr-2">
                    <Select value={r.type} onValueChange={(v) => updateRow(r.key, { type: v })}>
                      <SelectTrigger size="sm" className="w-full min-w-28">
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
                  </td>
                  <td className="py-1 pr-2">
                    <Input value={r.health} onChange={(e) => updateRow(r.key, { health: e.target.value })} placeholder="http://…/health (optional)" className="h-8 font-mono text-[12px]" aria-label="Health URL" />
                  </td>
                  <td className="py-1 text-center">
                    <Switch checked={r.critical} onCheckedChange={(v) => updateRow(r.key, { critical: v })} aria-label="Critical" />
                  </td>
                  <td className="py-1 pl-1">
                    <Button variant="ghost" size="icon-sm" onClick={() => setRows(rows.filter((x) => x.key !== r.key))} aria-label="Remove service">
                      <Trash2 className="text-muted-foreground" />
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && <p className="py-6 text-center text-sm text-muted-foreground">No services yet. Add one, or use the Add project wizard to detect them from Docker.</p>}
        </div>
      </Section>

      <Section
        id="deploy"
        icon={Rocket}
        title="Deploy"
        description="How a merged fix reaches each service when you press “Deploy this fix” on an incident. Nothing deploys on its own: the click is the approval."
      >
        <DeploySettings
          services={rows.map((r) => ({ key: r.key, name: r.name, type: r.type }))}
          value={deploys}
          onChange={(key, patch) => setDeploys((d) => ({ ...d, [key]: { ...(d[key] ?? defaultDeploy()), ...patch } }))}
          focus={focusService}
          hasRepository={!!repoUrl.trim()}
        />
      </Section>

      <Section
        id="policy"
        icon={ShieldCheck}
        title="Remediation policy"
        description="The allowlist: AutoOps can only take the actions enabled here. Auto runs without asking in autonomous mode; Human always waits for a click."
        actions={
          <div className="hidden items-center gap-3 text-[11px] text-muted-foreground md:flex">
            <span className="flex items-center gap-1">
              <span className="size-2 rounded-sm border border-dashed" /> off
            </span>
            <span className="flex items-center gap-1">
              <span className="size-2 rounded-sm bg-primary" /> auto
            </span>
            <span className="flex items-center gap-1">
              <span className="size-2 rounded-sm bg-warning" /> human
            </span>
          </div>
        }
      >
        {!serviceNames.length ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Add services first.</p>
        ) : (
          <div className="overflow-x-auto scrollbar-thin">
            <table className="w-full border-separate border-spacing-1 text-sm">
              <thead>
                <tr>
                  <th className="min-w-56 text-left text-xs font-medium text-muted-foreground">Action ↓ / Service →</th>
                  {serviceNames.map((s) => (
                    <th key={s} className="px-1 text-center font-mono text-xs font-medium">
                      {s}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {actions.map((a) => {
                  const risk = riskOf(a);
                  const desc = catalog.data?.find((c) => c.action === a)?.description;
                  return (
                    <tr key={a}>
                      <td className="pr-2">
                        <div className="flex items-center gap-2">
                          <code className="font-mono text-[12.5px]">{a}</code>
                          {desc && (
                            <Tip content={desc}>
                              <Info className="size-3 text-muted-foreground" />
                            </Tip>
                          )}
                          {risk && (
                            <span className="ml-auto">
                              <RiskBadge risk={risk} />
                            </span>
                          )}
                        </div>
                      </td>
                      {serviceNames.map((s) => (
                        <td key={s}>
                          <PolicyCell value={matrix[`${a}::${s}`] ?? "off"} risk={risk} onChange={(v) => setMatrix({ ...matrix, [`${a}::${s}`]: v })} />
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Info className="size-3" /> High-risk actions set to Auto are outlined in red — consider requiring a human.
            </p>
          </div>
        )}
      </Section>

      <div className="grid gap-4 lg:grid-cols-2">
        <Section id="telemetry" icon={Activity} title="Telemetry">
          <div className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="p-prom">Prometheus URL</Label>
              <Input id="p-prom" value={prometheus} onChange={(e) => setPrometheus(e.target.value)} placeholder="http://prometheus:9090" className="font-mono text-[13px]" />
            </div>
            <div className="grid gap-1.5">
              <Label>Logs source</Label>
              <Select value={logs} onValueChange={(v) => setLogs(v as "docker" | "loki")}>
                <SelectTrigger className="w-40">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="docker">docker</SelectItem>
                  <SelectItem value="loki">loki</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
        </Section>
        <Section id="repository" icon={GitBranch} title="Repository" description="Used by the code-fix agent to open pull requests (GitHub) or merge requests (GitLab).">
          <div className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="p-repo">Repository URL</Label>
              <Input id="p-repo" value={repoUrl} onChange={(e) => setRepoUrl(e.target.value)} placeholder="https://github.com/org/repo  or  https://gitlab.com/group/repo" className="font-mono text-[13px]" />
              {needsProviderChoice(repoUrl, repoProvider) && (
                <p className="text-[11px] text-warning">This host name has neither “github” nor “gitlab” in it: choose the provider below (self-hosted installs).</p>
              )}
            </div>
            <div className="grid max-w-xs gap-1.5">
              <Label htmlFor="p-provider">Provider</Label>
              <select
                  id="p-provider"
                  aria-label="Git provider"
                  value={repoProvider}
                  onChange={(e) => setRepoProvider(e.target.value as GitProvider)}
                  disabled={!repoUrl}
                  className="h-9 w-full rounded-lg border bg-transparent px-2.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50 dark:bg-input/30"
                >
                  {PROVIDER_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              <p className="text-[11px] text-muted-foreground">Detected: {providerLabel(detectProvider(repoUrl, repoProvider))}. Auto-detect knows github.com and any host containing “gitlab”.</p>
            </div>
            <div className="flex items-end gap-3">
              <div className="grid gap-1.5">
                <Label htmlFor="p-branch">Default branch</Label>
                <Input id="p-branch" value={repoBranch} onChange={(e) => setRepoBranch(e.target.value)} className="w-40 font-mono text-[13px]" disabled={!repoUrl} />
              </div>
              {initial.repository?.token_set !== undefined && repoToken === undefined && (
                <Badge variant={initial.repository.token_set ? "success" : "muted"} className="mb-2">
                  {initial.repository.token_set ? "Token set" : `No token — uses the global ${providerLabel(detectProvider(repoUrl, repoProvider))} token`}
                </Badge>
              )}
              {repoToken === "" && <Badge variant="critical" className="mb-2">Token will be cleared</Badge>}
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="p-token">{providerLabel(detectProvider(repoUrl, repoProvider))} token (write-only)</Label>
              <div className="flex gap-2">
                <Input
                  id="p-token"
                  type="password"
                  autoComplete="off"
                  value={repoToken ?? ""}
                  onChange={(e) => setRepoToken(e.target.value === "" ? undefined : e.target.value)}
                  placeholder={initial.repository?.token_set ? "•••••• unchanged (type to replace)" : (detectProvider(repoUrl, repoProvider) === "gitlab" ? "glpat-… (optional, falls back to the global token)" : "ghp_… (optional, falls back to the global token)")}
                  className="font-mono text-[13px]"
                  disabled={!repoUrl}
                />
                {initial.repository?.token_set && repoToken !== "" && (
                  <Button type="button" variant="outline" size="sm" onClick={() => setRepoToken("")}>
                    Clear
                  </Button>
                )}
                {repoToken !== undefined && (
                  <Button type="button" variant="ghost" size="sm" onClick={() => setRepoToken(undefined)}>
                    <Undo2 /> Undo
                  </Button>
                )}
              </div>
              <p className="text-[11px] text-muted-foreground">Stored on the server and never shown again. {tokenHelp(detectProvider(repoUrl, repoProvider))}</p>
            </div>
          </div>
        </Section>
      </div>

      {/* sticky save bar */}
      <div
        className={cn(
          "fixed right-0 bottom-0 left-0 z-20 border-t bg-background/90 backdrop-blur-md transition-transform md:left-[60px] lg:left-[232px]",
          dirty ? "translate-y-0" : "pointer-events-none translate-y-full opacity-0",
        )}
      >
        <div className="mx-auto flex max-w-[1520px] items-center gap-3 px-4 py-3 lg:px-6">
          <span className="size-2 rounded-full bg-warning" />
          <span className="text-sm">{isNew ? "New project" : "Unsaved changes"}</span>
          {errors.length > 0 && <span className="truncate text-xs text-critical">{errors[0]}</span>}
          <div className="ml-auto flex gap-2">
            {!isNew && (
              <Button variant="ghost" size="sm" onClick={discard}>
                <Undo2 /> Discard
              </Button>
            )}
            <Button size="sm" onClick={() => save.mutate()} disabled={!!errors.length || save.isPending}>
              <Save /> {isNew ? "Create project" : "Save changes"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
