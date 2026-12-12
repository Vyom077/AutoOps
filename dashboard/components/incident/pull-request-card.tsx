"use client";
import { useState } from "react";
import Link from "next/link";
import { ExternalLink, GitMerge, GitPullRequest, GitPullRequestClosed, RefreshCw, Rocket, Settings2, Terminal } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Tip } from "@/components/ui/tooltip";
import { RelativeTime } from "@/components/time";
import { DeployDialog } from "@/components/deploy/deploy-dialog";
import { useCheckPr } from "@/lib/mutations";
import { useDeployPlan, useHealth } from "@/lib/queries";
import type { IncidentDetail } from "@/lib/types";
import { deploymentHref, projectHref } from "@/lib/routes";

/** The fix pull request AutoOps opened for a code bug: where it stands and what happens next. */
export function PullRequestCard({ incident }: { incident: IncidentDetail }) {
  const check = useCheckPr();
  const health = useHealth();
  const [confirm, setConfirm] = useState(false);
  const url = incident.labels?.pull_request;
  const gitlab = !!url && /\/merge_requests\/\d+/.test(url);
  const resolved = incident.status === "resolved";
  const state = resolved ? "merged" : (incident.labels?.pr_state ?? "open");
  const plan = useDeployPlan(incident.id, !!url && state === "merged" && !resolved);
  if (!url) return null;
  const number = url.match(/\/(?:pull|merge_requests)\/(\d+)/)?.[1];
  const noun = gitlab ? "merge request" : "pull request";
  const host = gitlab ? "GitLab" : "GitHub";
  const interval = health.data?.pr_watch_interval_seconds;
  const checkedAt = incident.labels?.pr_checked_at;
  const mergedAt = incident.labels?.pr_merged_at;
  const mergedBy = incident.labels?.pr_merged_by;
  const sha = incident.labels?.pr_merge_sha;

  const view =
    state === "merged"
      ? {
          icon: GitMerge,
          badge: <Badge variant="success">{resolved ? "Merged · verified" : "Merged · waiting for deploy"}</Badge>,
          text: resolved
            ? "The fix was merged, deployed and the service has recovered."
            : "Merged. Merging does not deploy it: a new container with the fix has to be running. Deploy it from here (one click, watch it live), or deploy it yourself and press the button below. AutoOps resolves this incident once the service is healthy and the alert is quiet.",
        }
      : state === "closed"
        ? {
            icon: GitPullRequestClosed,
            badge: <Badge variant="warning">Closed without merging</Badge>,
            text: `The ${noun} was closed, so the bug is still live. This incident stays open for you.`,
          }
        : {
            icon: GitPullRequest,
            badge: <Badge variant="info">Open · needs your review</Badge>,
            text: `Review the diff on ${host} and merge it. You don't need to press anything here: AutoOps notices the merge by itself.`,
          };
  const Icon = view.icon;
  const p = plan.data;

  return (
    <Card className="min-w-0 p-4" data-testid="pr-card">
      <div className="flex flex-wrap items-center gap-2">
        <Icon className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold">Fix {noun}</h3>
        <a href={url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-mono text-[12.5px] text-primary hover:underline">
          {number ? (gitlab ? `!${number}` : `#${number}`) : "open"} <ExternalLink className="size-3" />
        </a>
        <div className="ml-auto">{view.badge}</div>
      </div>
      <p className="mt-2 text-[13px] leading-relaxed text-foreground/85">{view.text}</p>

      {state === "open" && !resolved && (
        <p className="mt-2 flex flex-wrap items-center gap-x-2 text-[12px] text-muted-foreground" data-testid="pr-auto-check">
          <span className="inline-flex items-center gap-1.5">
            <span className="size-1.5 animate-pulse rounded-full bg-info" />
            {interval === 0 ? "Automatic checking is off (AUTOOPS_PR_WATCH_INTERVAL_SECONDS=0)." : `AutoOps checks this automatically${interval ? ` every ${interval} s` : ""}`}
          </span>
          {interval !== 0 && (
            <span>
              · last checked {checkedAt ? <RelativeTime iso={checkedAt} /> : "a moment ago"}
            </span>
          )}
          {health.data?.git_webhook_enabled && <span>· instant via webhook</span>}
        </p>
      )}
      {state === "merged" && (mergedAt || sha) && (
        <p className="mt-2 text-[12px] text-muted-foreground" data-testid="pr-merged-info">
          Merged{mergedBy ? <> by <span className="text-foreground/85">{mergedBy}</span></> : null}
          {mergedAt ? <> <RelativeTime iso={mergedAt} /></> : null}
          {sha ? <> · commit <span className="font-mono text-foreground/85">{sha.slice(0, 8)}</span></> : null}
        </p>
      )}

      {state === "merged" && !resolved && (
        <div className="mt-3 flex flex-wrap items-center gap-2" data-testid="pr-deploy">
          {p?.active_deployment_id ? (
            <Button size="sm" asChild>
              <Link href={deploymentHref(p.active_deployment_id)}>
                <Terminal /> Deployment in progress: open console
              </Link>
            </Button>
          ) : p?.can_deploy ? (
            <Button size="sm" onClick={() => setConfirm(true)} data-testid="deploy-button">
              <Rocket /> Deploy this fix
            </Button>
          ) : (
            <Tip content={p?.reason ?? "Checking whether this fix can be deployed from here…"}>
              <span>
                <Button size="sm" disabled data-testid="deploy-button" data-reason={p?.reason_code ?? "loading"}>
                  <Rocket /> Deploy this fix
                </Button>
              </span>
            </Tip>
          )}
          {p && !p.can_deploy && p.reason_code === "no_config" && p.project && (
            <Button size="sm" variant="outline" asChild>
              <Link href={`${projectHref(p.project)}&service=${encodeURIComponent(p.service ?? "")}#deploy`} data-testid="deploy-setup-link">
                <Settings2 /> Set up deploy for {p.service}
              </Link>
            </Button>
          )}
          {p && !p.can_deploy && p.reason && p.reason_code !== "no_config" && p.reason_code !== "in_progress" && (
            <span className="text-[12px] text-muted-foreground" data-testid="deploy-reason">{p.reason}</span>
          )}
          {p?.latest_deployment_id && !p.active_deployment_id && (
            <Link href={deploymentHref(p.latest_deployment_id)} className="text-[12px] text-primary hover:underline">
              View the last deployment
            </Link>
          )}
        </div>
      )}

      {!resolved && state !== "closed" && (
        <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
          <button
            type="button"
            className="inline-flex items-center gap-1 text-primary hover:underline disabled:opacity-50"
            disabled={check.isPending}
            onClick={() => check.mutate({ id: incident.id, deployed: state === "merged" })}
            data-testid="pr-check-now"
          >
            <RefreshCw className={check.isPending ? "size-3 animate-spin" : "size-3"} /> {state === "merged" ? "I deployed it myself: check now" : "Check now"}
          </button>
          <span>or use Resolve to close it yourself</span>
        </div>
      )}
      {p && p.can_deploy && <DeployDialog plan={p} open={confirm} onOpenChange={setConfirm} />}
    </Card>
  );
}
