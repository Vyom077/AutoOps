"use client";
import { useRouter } from "next/navigation";
import { Hammer, HeartPulse, Rocket, RotateCcw, Container, Webhook, Download } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { useDeploy } from "@/lib/mutations";
import { shortSha } from "./deploy-status";
import type { DeployPlan } from "@/lib/types";
import { deploymentHref } from "@/lib/routes";

/** The confirmation before a deployment: says exactly what is about to happen. */
export function DeployDialog({ plan, open, onOpenChange }: { plan: DeployPlan; open: boolean; onOpenChange: (o: boolean) => void }) {
  const router = useRouter();
  const deploy = useDeploy();
  const start = async () => {
    const dep = await deploy.mutateAsync(plan.incident_id);
    onOpenChange(false);
    router.push(deploymentHref(dep.id));
  };
  const steps: { icon: typeof Hammer; title: string; text: React.ReactNode }[] = [];
  if (plan.method === "build") {
    steps.push({
      icon: Download,
      title: "Fetch the merged source",
      text: (
        <>
          <code>{plan.repo_url}</code> at <code>{shortSha(plan.commit)}</code>
          {plan.context && plan.context !== "." ? (
            <>
              , folder <code>{plan.context}</code>
            </>
          ) : null}
        </>
      ),
    });
    steps.push({
      icon: Hammer,
      title: "Build the image",
      text: (
        <>
          <code>{plan.dockerfile}</code> → <code>{plan.image}</code> (the running service is not touched while it builds)
        </>
      ),
    });
  } else if (plan.method === "pull") {
    steps.push({ icon: Download, title: "Pull the image", text: <code>{plan.image}</code> });
  } else if (plan.method === "webhook") {
    steps.push({ icon: Webhook, title: "Call your deploy webhook", text: <>POST to <code>{plan.webhook_host ?? "your CI/CD"}</code> with the project, service and commit</> });
  }
  steps.push({
    icon: Container,
    title: plan.method === "webhook" ? "Wait for the new container" : "Replace the container",
    text: (
      <>
        <code>{plan.container}</code>
        {plan.image_before ? (
          <>
            {" "}
            (now running <code>{plan.image_before}</code>)
          </>
        ) : null}
        . {plan.downtime_note}
      </>
    ),
  });
  steps.push({
    icon: HeartPulse,
    title: "Health check and verification",
    text: <>Up to {plan.health_timeout_seconds}s for the service to be healthy, then the incident is checked and resolved only if the alert is quiet.</>,
  });
  steps.push({
    icon: RotateCcw,
    title: plan.auto_rollback ? "Automatic rollback is ON" : "Automatic rollback is OFF",
    text: plan.auto_rollback ? "If the new version is not healthy, AutoOps restores the previous image." : "If the new version is unhealthy it stays up; you can roll back from the deployment page.",
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl" data-testid="deploy-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Rocket className="size-4 text-primary" /> Deploy this fix to {plan.service}?
          </DialogTitle>
          <DialogDescription>
            Project <span className="font-medium text-foreground">{plan.project}</span>. This is the approval: AutoOps will do exactly the following, and you can watch it live on the next screen.
          </DialogDescription>
        </DialogHeader>
        <ol className="space-y-2.5">
          {steps.map((s, i) => (
            <li key={i} className="flex gap-3 text-[13px]">
              <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
                <s.icon className="size-3.5" />
              </span>
              <div className="min-w-0">
                <div className="font-medium">{s.title}</div>
                <div className="text-muted-foreground [&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:font-mono [&_code]:text-[11.5px] [&_code]:text-foreground/90 break-words">{s.text}</div>
              </div>
            </li>
          ))}
        </ol>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={deploy.isPending}>
            Cancel
          </Button>
          <Button onClick={start} disabled={deploy.isPending} data-testid="deploy-confirm">
            <Rocket /> {deploy.isPending ? "Starting…" : "Deploy now"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
