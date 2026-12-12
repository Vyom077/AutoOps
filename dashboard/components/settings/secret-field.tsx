"use client";
import { useState } from "react";
import { CheckCircle2, Eye, EyeOff, KeyRound, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { SecretSource } from "@/lib/types";

/** Write-only secret: shows whether it's set, never the value. undefined = keep, "" = clear. */
export function SecretField({ id, isSet, source, value, onChange, placeholder }: { id: string; isSet: boolean; source?: SecretSource; value: string | undefined; onChange: (v: string | undefined) => void; placeholder: string }) {
  const [show, setShow] = useState(false);
  const clearing = value === "" && isSet;
  const replacing = !!value;
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <div className="relative flex-1">
          <KeyRound className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            id={id}
            type={show ? "text" : "password"}
            autoComplete="off"
            value={value ?? ""}
            onChange={(e) => onChange(e.target.value === "" ? undefined : e.target.value)}
            placeholder={isSet ? "•••••••••••••• (unchanged — type to replace)" : placeholder}
            className={cn("h-8 pr-9 pl-8 font-mono text-[13px]", clearing && "line-through")}
          />
          <button type="button" onClick={() => setShow(!show)} className="absolute top-1/2 right-2.5 -translate-y-1/2 text-muted-foreground hover:text-foreground" aria-label={show ? "Hide" : "Show"}>
            {show ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
          </button>
        </div>
        {isSet && !clearing && (
          <Button variant="outline" size="sm" onClick={() => onChange("")}>
            Clear
          </Button>
        )}
        {(clearing || replacing) && (
          <Button variant="ghost" size="sm" onClick={() => onChange(undefined)}>
            <Undo2 /> Undo
          </Button>
        )}
      </div>
      <div className="text-[11px]">
        {clearing ? (
          <span className="text-critical">Will be cleared on save</span>
        ) : replacing ? (
          <span className="text-warning">Will be replaced on save</span>
        ) : isSet ? (
          <span className="inline-flex items-center gap-1 text-success">
            <CheckCircle2 className="size-3" /> Set — stored server-side, never shown
            {source === "dashboard" && <span className="ml-1 text-muted-foreground">· from the dashboard</span>}
            {source === "env" && <span className="ml-1 text-muted-foreground">· from .env (a dashboard value would override it)</span>}
          </span>
        ) : (
          <span className="text-muted-foreground">Not set</span>
        )}
      </div>
    </div>
  );
}
