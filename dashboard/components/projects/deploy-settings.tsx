"use client";
import { useEffect, useRef } from "react";
import { Eye, EyeOff, Rocket } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { DeployConfig, DeployMethod } from "@/lib/types";

export const DEPLOY_METHODS: { value: DeployMethod; label: string; help: string }[] = [
  { value: "none", label: "Not set (I deploy myself)", help: "AutoOps never deploys this service. After a merge, deploy it your way and press “I deployed it” on the incident." },
  {
    value: "build",
    label: "Build from the repository",
    help: "AutoOps downloads the merged commit from your Git host (needs the repository token), builds the folder below on your Docker host and replaces the container. Nothing has to be mounted into AutoOps.",
  },
  { value: "pull", label: "Pull an image your CI publishes", help: "Your CI builds and pushes an image on merge. AutoOps pulls that tag and replaces the container. Needs the registry to be reachable from the Docker host." },
  { value: "webhook", label: "Call my deploy webhook", help: "AutoOps POSTs the project, service and commit to your CI/CD (GitHub Actions dispatch, Portainer, Coolify, a script ...) and waits for the container to be replaced." },
];

export const defaultDeploy = (): DeployConfig => ({ method: "none", context: ".", dockerfile: "Dockerfile", image: null, webhook_url: null, health_timeout_seconds: 90, auto_rollback: true });

interface Item {
  key: number;
  name: string;
  type: string;
}

export function DeploySettings({
  services,
  value,
  onChange,
  focus,
  hasRepository,
}: {
  services: Item[];
  value: Record<number, DeployConfig>;
  onChange: (key: number, patch: Partial<DeployConfig>) => void;
  focus?: string | null;
  hasRepository: boolean;
}) {
  const focusRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (focus && focusRef.current) focusRef.current.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [focus]);
  const rows = services.filter((s) => s.name.trim());
  if (!rows.length) return <p className="py-4 text-center text-sm text-muted-foreground">Add services first.</p>;
  return (
    <div className="space-y-3" data-testid="deploy-settings">
      {rows.map((s) => {
        const cfg = value[s.key] ?? defaultDeploy();
        const method = DEPLOY_METHODS.find((m) => m.value === cfg.method) ?? DEPLOY_METHODS[0];
        const focused = focus === s.name.trim();
        return (
          <div key={s.key} ref={focused ? focusRef : undefined} className={cn("rounded-lg border p-3", focused && "ring-2 ring-primary/50")} data-testid={`deploy-service-${s.name.trim()}`}>
            <div className="flex flex-wrap items-center gap-2">
              <Rocket className="size-3.5 text-muted-foreground" />
              <span className="font-mono text-[13px] font-medium">{s.name.trim()}</span>
              <Badge variant={cfg.method === "none" ? "muted" : "success"}>{cfg.method === "none" ? "manual" : cfg.method}</Badge>
              <div className="ml-auto w-full sm:w-64">
                <Select value={cfg.method} onValueChange={(v) => onChange(s.key, { method: v as DeployMethod })}>
                  <SelectTrigger size="sm" className="w-full" aria-label={`Deploy method for ${s.name}`} data-testid="deploy-method">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {DEPLOY_METHODS.map((m) => (
                      <SelectItem key={m.value} value={m.value}>
                        {m.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <p className="mt-2 text-xs text-muted-foreground">{method.help}</p>

            {cfg.method === "build" && (
              <div className="mt-3 grid gap-3 sm:grid-cols-3">
                <Field label="Build context" hint="Folder of the repository to build (default: the root)">
                  <Input value={cfg.context ?? "."} onChange={(e) => onChange(s.key, { context: e.target.value })} placeholder="." className="h-8 font-mono text-[13px]" />
                </Field>
                <Field label="Dockerfile" hint="Relative to the context">
                  <Input value={cfg.dockerfile ?? "Dockerfile"} onChange={(e) => onChange(s.key, { dockerfile: e.target.value })} placeholder="Dockerfile" className="h-8 font-mono text-[13px]" />
                </Field>
                <Field label="Image tag" hint="Optional. Default: the tag the container runs now">
                  <Input value={cfg.image ?? ""} onChange={(e) => onChange(s.key, { image: e.target.value || null })} placeholder="myapp-api:latest" className="h-8 font-mono text-[13px]" />
                </Field>
                {!hasRepository && <p className="text-xs text-warning sm:col-span-3">This project has no repository yet: add it under Repository above, or the build cannot fetch the source.</p>}
              </div>
            )}
            {cfg.method === "pull" && (
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <Field label="Image to pull" hint="The tag your CI publishes, e.g. registry.example.com/shop/api:stable">
                  <Input value={cfg.image ?? ""} onChange={(e) => onChange(s.key, { image: e.target.value || null })} placeholder="registry.example.com/shop/api:stable" className="h-8 font-mono text-[13px]" data-testid="deploy-image" />
                </Field>
              </div>
            )}
            {cfg.method === "webhook" && (
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <Field label="Webhook URL" hint="https://… (AutoOps never shows the query string in logs)">
                  <Input value={cfg.webhook_url ?? ""} onChange={(e) => onChange(s.key, { webhook_url: e.target.value || null })} placeholder="https://ci.example.com/hooks/deploy" className="h-8 font-mono text-[13px]" data-testid="deploy-webhook-url" />
                </Field>
                <Field label="Bearer token" hint={cfg.webhook_token_set && cfg.webhook_token === undefined ? "A token is set. Type to replace it, or clear it below." : "Optional. Sent as Authorization: Bearer …"}>
                  <div className="flex items-center gap-2">
                    <Input
                      type="password"
                      autoComplete="off"
                      value={cfg.webhook_token ?? ""}
                      onChange={(e) => onChange(s.key, { webhook_token: e.target.value.trim() })}
                      placeholder={cfg.webhook_token_set ? "•••••••• (set)" : "optional"}
                      className="h-8 font-mono text-[13px]"
                      data-testid="deploy-webhook-token"
                    />
                    {cfg.webhook_token_set && (
                      <button type="button" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground" onClick={() => onChange(s.key, { webhook_token: "", webhook_token_set: false })}>
                        {cfg.webhook_token === "" ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />} Clear
                      </button>
                    )}
                  </div>
                </Field>
              </div>
            )}

            {cfg.method !== "none" && (
              <div className="mt-3 flex flex-wrap items-center gap-x-6 gap-y-2 border-t pt-3">
                <Field label="Health timeout (seconds)" hint="How long to wait for it to be healthy" inline>
                  <Input
                    type="number"
                    min={1}
                    max={3600}
                    value={cfg.health_timeout_seconds ?? 90}
                    onChange={(e) => onChange(s.key, { health_timeout_seconds: Math.max(1, Math.min(3600, Number(e.target.value) || 90)) })}
                    className="h-8 w-24 font-mono text-[13px]"
                  />
                </Field>
                <label className="flex items-center gap-2 text-xs">
                  <Switch checked={cfg.auto_rollback ?? true} onCheckedChange={(v) => onChange(s.key, { auto_rollback: v })} aria-label="Automatic rollback" />
                  <span>
                    <span className="font-medium">Roll back automatically</span>
                    <span className="block text-muted-foreground">if the new version is not healthy</span>
                  </span>
                </label>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function Field({ label, hint, children, inline }: { label: string; hint?: string; children: React.ReactNode; inline?: boolean }) {
  return (
    <div className={cn("space-y-1", inline && "flex items-center gap-3 space-y-0")}>
      <div>
        <Label className="text-xs">{label}</Label>
        {hint && <p className="text-[11px] leading-snug text-muted-foreground">{hint}</p>}
      </div>
      {children}
    </div>
  );
}
