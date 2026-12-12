import { ExternalLink } from "lucide-react";
import { Card } from "@/components/ui/card";
import { SourceBadge, TestBadge, isTestIncident } from "@/components/status";
import { formatDateTime } from "@/lib/format";
import { INTERNAL_LABELS, type IncidentDetail } from "@/lib/types";

const HIDDEN = new Set<string>(INTERNAL_LABELS);

/** Only http(s) links are rendered as links: labels come from alert payloads. */
function prLink(url: string) {
  try {
    const u = new URL(url);
    if (u.protocol !== "https:" && u.protocol !== "http:") return null;
    return { href: u.href, text: u.host + u.pathname.replace(/\/$/, "") };
  } catch {
    return null;
  }
}

export function DetailsCard({ incident }: { incident: IncidentDetail }) {
  const rows: [string, React.ReactNode][] = [
    ["Started", formatDateTime(incident.started_at)],
    ["Created", formatDateTime(incident.created_at)],
    ["Resolved", formatDateTime(incident.resolved_at)],
    ["Source", <span key="src" className="inline-flex flex-wrap items-center gap-1.5"><SourceBadge source={incident.source} />{isTestIncident(incident) && <TestBadge />}</span>],
  ];
  // internal bookkeeping labels are not alert details; the PR gets a real link
  const labels = Object.entries(incident.labels ?? {}).filter(([k]) => !HIDDEN.has(k));
  return (
    <Card>
      <div className="border-b px-4 py-2.5">
        <h3 className="text-sm font-semibold">Alert details</h3>
      </div>
      <div className="space-y-3 p-4 text-[13px]">
        {incident.description && <p className="text-muted-foreground">{incident.description}</p>}
        <dl className="grid grid-cols-[88px_1fr] gap-x-3 gap-y-1.5">
          {rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="tabular">{v}</dd>
            </div>
          ))}
        </dl>
        {labels.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {labels.map(([k, v]) => {
              const link = k === "pull_request" ? prLink(v) : null;
              return (
                <code key={k} className="max-w-full rounded border bg-muted/40 px-1.5 py-0.5 font-mono text-[11px] break-all">
                  <span className="text-muted-foreground">{k}=</span>
                  {link ? (
                    <a href={link.href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">
                      {link.text} <ExternalLink className="size-3" />
                    </a>
                  ) : (
                    v
                  )}
                </code>
              );
            })}
          </div>
        )}
      </div>
    </Card>
  );
}
