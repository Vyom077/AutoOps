"use client";
import Link from "next/link";
import { Cpu, ShieldAlert, ShieldCheck } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Egress } from "@/lib/types";

/** The one-glance answer to "what leaves my network?" */
export function EgressBanner({ egress, className }: { egress: Egress; className?: string }) {
  const isModel = (id: string) => id === "llm" || id === "anthropic" || id === "gemini";
  const others = egress.destinations.filter((d) => !isModel(d.id) && d.enabled);
  const llm = egress.destinations.find((d) => d.id === "llm");
  // every hosted model provider that really receives data (OpenAI, Claude, Gemini)
  const providers = egress.destinations.filter((d) => isModel(d.id) && d.enabled);
  const providerNames = providers.map((d) => d.name).join(", ") || "OpenAI";
  const providerHosts = providers.map((d) => d.host).filter(Boolean).join(", ");
  const names = others.map((d) => d.name).join(" and ");

  let tone: "success" | "info" | "warning" | "critical" = "success";
  let Icon = ShieldCheck;
  let title = "";
  let body: React.ReactNode = null;

  if (egress.llm_mode === "off") {
    title = others.length ? "No data is sent to any AI model" : "Nothing leaves your network";
    body = others.length ? (
      <>
        AI mode is <strong>Off</strong>: incidents are diagnosed with built-in rules, on this server. The only outbound calls are the integrations you enabled: {names}.
      </>
    ) : (
      <>
        AI mode is <strong>Off</strong>: incidents are diagnosed with built-in rules, on this server, and no integration is enabled. AutoOps makes no outbound calls.
      </>
    );
  } else if (egress.llm_mode === "local") {
    tone = "info";
    Icon = Cpu;
    title = "Data stays inside your network";
    body = (
      <>
        AI requests go only to your local model{llm?.host ? <> at <code className="font-mono">{llm.host}</code></> : ""}. Nothing is sent to a hosted AI provider{others.length ? `; the integrations you enabled (${names}) are the only other outbound calls` : ""}.
      </>
    );
  } else if (!egress.redact) {
    tone = "critical";
    Icon = ShieldAlert;
    title = `Raw log excerpts are sent to ${providerNames}`;
    body = (
      <>
        Redaction is <strong>off</strong>, so secrets in logs could leave your network. Turn redaction on, or switch the AI mode to Off or Local, in <Link href="/settings" className="underline">Settings</Link>.
      </>
    );
  } else {
    tone = "warning";
    Icon = ShieldAlert;
    title = `Redacted excerpts are sent to ${providerNames}`;
    body = (
      <>
        To diagnose incidents, AutoOps sends log excerpts and metric values to {providerHosts || llm?.host || "your AI provider"} after removing secrets and personal data. Switch the AI mode to <strong>Off</strong> or <strong>Local</strong> in <Link href="/settings" className="underline">Settings</Link> to keep everything inside.
      </>
    );
  }

  return (
    <div
      role="status"
      data-testid="egress-banner"
      data-tone={tone}
      className={cn(
        "flex items-start gap-3 rounded-xl border p-4",
        tone === "success" && "border-success/40 bg-success/[0.08]",
        tone === "info" && "border-info/40 bg-info/[0.08]",
        tone === "warning" && "border-warning/40 bg-warning/[0.08]",
        tone === "critical" && "border-critical/40 bg-critical/[0.08]",
        className,
      )}
    >
      <span
        className={cn(
          "flex size-9 shrink-0 items-center justify-center rounded-lg",
          tone === "success" && "bg-success/15 text-success",
          tone === "info" && "bg-info/15 text-info",
          tone === "warning" && "bg-warning/15 text-warning",
          tone === "critical" && "bg-critical/15 text-critical",
        )}
      >
        <Icon className="size-5" />
      </span>
      <div className="min-w-0">
        <h2 className="text-sm font-semibold">{title}</h2>
        <p className="mt-0.5 text-[13px] text-muted-foreground">{body}</p>
      </div>
    </div>
  );
}
