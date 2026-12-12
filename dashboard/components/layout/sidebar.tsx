"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { NAV, isActive } from "./nav";
import { Logo } from "./logo";
import { cn } from "@/lib/utils";
import { useIncidents, useApprovalQueue, useHealth } from "@/lib/queries";
import { Tip } from "@/components/ui/tooltip";
import { Badge } from "@/components/ui/badge";
import { Cpu, Layers, LogOut, ShieldCheck } from "lucide-react";
import { useAuth, useLogout } from "@/lib/auth";

function useCounts() {
  const incidents = useIncidents({});
  const approvals = useApprovalQueue();
  const active = (incidents.data ?? []).filter((i) => i.status !== "resolved" && i.status !== "escalated").length;
  return { "/incidents": active, "/": approvals.items.length } as Record<string, number>;
}

export function SidebarNav({ collapsed = false, onNavigate }: { collapsed?: boolean; onNavigate?: () => void }) {
  const pathname = usePathname();
  const counts = useCounts();
  const groups = [...new Set(NAV.map((n) => n.group))];
  return (
    <nav className="flex flex-col gap-4">
      {groups.map((g) => (
        <div key={g} className="flex flex-col gap-0.5">
          {!collapsed && <div className="px-2.5 pb-1 text-[10.5px] font-medium tracking-wider text-muted-foreground/70 uppercase">{g}</div>}
          {NAV.filter((n) => n.group === g).map((n) => {
            const active = isActive(pathname, n.href);
            const count = counts[n.href];
            const link = (
              <Link
                key={n.href}
                href={n.href}
                onClick={onNavigate}
                className={cn(
                  "group relative flex h-8 items-center gap-2.5 rounded-md px-2.5 text-[13px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground",
                  active && "bg-accent text-foreground",
                  collapsed && "justify-center px-0",
                )}
              >
                {active && <span className="absolute top-1.5 bottom-1.5 left-0 w-0.5 rounded-full bg-primary" />}
                <n.icon className={cn("size-4 shrink-0", active ? "text-primary" : "")} />
                {!collapsed && <span className="flex-1 truncate">{n.label}</span>}
                {!!count && !collapsed && (
                  <span
                    className={cn(
                      "rounded px-1.5 text-[10.5px] font-semibold tabular",
                      n.href === "/" ? "bg-warning/15 text-warning" : "bg-critical/15 text-critical",
                    )}
                  >
                    {count}
                  </span>
                )}
                {!!count && collapsed && <span className={cn("absolute top-1 right-1 size-1.5 rounded-full", n.href === "/" ? "bg-warning" : "bg-critical")} />}
              </Link>
            );
            return collapsed ? (
              <Tip key={n.href} content={n.label} side="right">
                {link}
              </Tip>
            ) : (
              link
            );
          })}
        </div>
      ))}
    </nav>
  );
}

const PROVIDER_SHORT: Record<string, string> = { openai: "OpenAI", anthropic: "Claude", gemini: "Gemini" };

/** "LLM: OpenAI", "LLM: Claude + Gemini", "LLM: local model", "LLM off (rule-based)". */
function llmLabel(mode: "off" | "openai" | "local", providers: string[] | undefined, primary: string | undefined): string {
  if (mode === "off") return "LLM off (rule-based)";
  if (mode === "local") return "LLM: local model";
  const names = (providers?.length ? providers : primary ? [primary] : ["openai"]).map((p) => PROVIDER_SHORT[p] ?? p);
  return `LLM: ${names.join(" + ")}`;
}

function HealthFooter({ collapsed }: { collapsed: boolean }) {
  const { data, isError } = useHealth();
  const { authEnabled, status } = useAuth();
  const logout = useLogout();
  const lite = data?.lite;
  const llmMode = data?.llm_mode ?? (data ? (data.llm in PROVIDER_SHORT ? "openai" : "off") : undefined);
  const llmText = llmMode ? llmLabel(llmMode, data?.llm_providers, data?.llm) : "";
  // [label, state]: "ok" green, "off" neutral (intentionally not used), "bad" red
  const checks: [string, "ok" | "off" | "bad"][] = data
    ? [
        ["Docker", data.docker ? "ok" : "bad"],
        ["LLM", llmMode === "off" ? "off" : data.llm in PROVIDER_SHORT || llmMode === "local" ? "ok" : "bad"],
        ["Vector DB", data.qdrant ? "ok" : lite ? "off" : "bad"],
        ["Prometheus", data.prometheus === "not configured" ? "off" : data.prometheus ? "ok" : lite ? "off" : "bad"],
      ]
    : [];
  const allOk = !!data && checks.every((c) => c[1] !== "bad");
  const label = isError ? "API unreachable" : !data ? "Checking…" : allOk ? "All systems normal" : "Degraded";
  const dot = isError ? "bg-critical" : !data ? "bg-pending" : allOk ? "bg-success" : "bg-warning";
  const dotFor = (st: "ok" | "off" | "bad") => (st === "ok" ? "bg-success" : st === "off" ? "bg-muted-foreground/40" : "bg-critical");
  if (collapsed)
    return (
      <Tip content={`${label}${lite !== undefined ? ` · ${lite ? "Lite" : "Full"}` : ""}${llmMode ? ` · ${llmText}` : ""}`} side="right">
        <div className="flex justify-center py-2">
          <span className={cn("size-2 rounded-full", dot)} />
        </div>
      </Tip>
    );
  return (
    <div className="rounded-lg border bg-card/50 p-2.5">
      <div className="flex items-center gap-2 text-xs font-medium">
        <span className={cn("size-2 rounded-full", dot)} />
        {label}
      </div>
      {data && (
        <div className="mt-2 grid grid-cols-2 gap-x-2 gap-y-1">
          {checks.map(([n, st]) => (
            <div key={n} className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <span className={cn("size-1.5 rounded-full", dotFor(st))} />
              {n}
            </div>
          ))}
        </div>
      )}
      {data && (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {lite !== undefined && (
            <Tip content={lite ? "Two containers: AutoOps + dashboard, data in one volume" : "Full stack: monitoring stack and external databases"}>
              <Badge variant="muted" className="gap-1">
                <Layers /> {lite ? "Lite" : "Full"}
              </Badge>
            </Tip>
          )}
          {llmMode && (
            <Link href="/privacy">
              <Badge variant={llmMode === "off" ? "success" : "muted"} className="gap-1">
                {llmMode === "off" ? <ShieldCheck /> : <Cpu />} {llmText}
              </Badge>
            </Link>
          )}
        </div>
      )}
      <div className="mt-2 flex items-center justify-between">
        {data && <span className="font-mono text-[10px] text-muted-foreground/70">v{data.version}</span>}
        {authEnabled && status === "authed" && (
          <button
            type="button"
            onClick={() => logout.mutate()}
            className="ml-auto inline-flex items-center gap-1 rounded text-[11px] text-muted-foreground transition-colors hover:text-foreground"
          >
            <LogOut className="size-3" /> Sign out
          </button>
        )}
      </div>
    </div>
  );
}

export function Sidebar() {
  return (
    <>
      {/* full sidebar ≥ lg */}
      <aside className="sticky top-0 hidden h-svh w-[232px] shrink-0 flex-col border-r bg-sidebar lg:flex">
        <div className="flex h-14 items-center px-4">
          <Link href="/">
            <Logo />
          </Link>
        </div>
        <div className="flex-1 overflow-y-auto px-2.5 py-3 scrollbar-thin">
          <SidebarNav />
        </div>
        <div className="p-3">
          <HealthFooter collapsed={false} />
        </div>
      </aside>
      {/* icon rail md..lg */}
      <aside className="sticky top-0 hidden h-svh w-[60px] shrink-0 flex-col border-r bg-sidebar md:flex lg:hidden">
        <div className="flex h-14 items-center justify-center">
          <Link href="/">
            <Logo compact />
          </Link>
        </div>
        <div className="flex-1 overflow-y-auto px-2 py-3">
          <SidebarNav collapsed />
        </div>
        <div className="p-2">
          <HealthFooter collapsed />
        </div>
      </aside>
    </>
  );
}
