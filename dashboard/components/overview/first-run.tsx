"use client";
import Link from "next/link";
import { ArrowRight, Container, FlaskConical, Network, Plus, ShieldCheck } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";

const STEPS = [
  { icon: Container, title: "Pick a running Compose project", text: "AutoOps lists what is running on this machine and detects the services." },
  { icon: Network, title: "Connect and choose how careful to be", text: "It joins the project's network (your containers are not changed) and you pick Observe, Safe auto-fix or Full." },
  { icon: FlaskConical, title: "Send a test incident", text: "See detection, diagnosis and a proposed fix work end to end before a real outage." },
];

/** Shown on the Overview when no project exists yet. */
export function FirstRun() {
  return (
    <Card className="relative overflow-hidden">
      <div aria-hidden className="pointer-events-none absolute inset-0 bg-[radial-gradient(50%_60%_at_20%_0%,color-mix(in_oklab,var(--primary)_12%,transparent),transparent)]" />
      <div className="relative px-6 py-10 sm:px-10 sm:py-12">
        <div className="mb-4 flex size-11 items-center justify-center rounded-xl bg-primary/15 text-primary">
          <ShieldCheck className="size-6" />
        </div>
        <h2 className="text-2xl font-semibold tracking-tight">Add your first project</h2>
        <p className="mt-2 max-w-xl text-sm text-muted-foreground">
          AutoOps is your self-hosted on-call engineer for Docker Compose. Point it at a running project and it watches containers, logs and health checks, finds the root cause when something breaks and proposes (or runs) the fix. It takes about two minutes.
        </p>
        <div className="mt-6 flex flex-wrap items-center gap-3">
          <Button size="lg" asChild>
            <Link href="/projects/new">
              <Plus /> Add your first project <ArrowRight />
            </Link>
          </Button>
          <span className="text-xs text-muted-foreground">Nothing in your compose files or containers is edited.</span>
        </div>
        <ol className="mt-8 grid gap-3 md:grid-cols-3">
          {STEPS.map((s, i) => (
            <li key={s.title} className="rounded-xl border bg-card/60 p-4">
              <div className="flex items-center gap-2 text-sm font-medium">
                <span className="flex size-6 items-center justify-center rounded-full border text-xs text-muted-foreground">{i + 1}</span>
                <s.icon className="size-4 text-muted-foreground" />
              </div>
              <p className="mt-2 text-sm font-medium">{s.title}</p>
              <p className="mt-1 text-xs text-muted-foreground">{s.text}</p>
            </li>
          ))}
        </ol>
      </div>
    </Card>
  );
}
