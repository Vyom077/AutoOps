"use client";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { DeployConsole } from "@/components/deploy/deploy-console";

function Deployment() {
  const id = useSearchParams().get("id") ?? "";
  // a new id is a new console: its log and scroll state must not carry over
  return <DeployConsole key={id} id={id} />;
}

export default function DeploymentPage() {
  return (
    <Suspense fallback={null}>
      <Deployment />
    </Suspense>
  );
}
