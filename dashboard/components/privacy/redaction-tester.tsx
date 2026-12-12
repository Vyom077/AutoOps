"use client";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Eraser, Loader2, ScanSearch } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { api, errorMessage } from "@/lib/api";
import type { RedactPreview } from "@/lib/types";

const SAMPLE = `2026-11-02T10:14:07Z ERROR payments: charge failed for ana.silva@example.com
  Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r
  DATABASE_URL=postgres://billing:s3cr3tPassw0rd@db.internal:5432/billing
  password=hunter2  OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwx
  card 4111 1111 1111 1111 declined`;

const TOKEN = /(\[REDACTED:[a-z_]+\])/g;

export function Highlighted({ text }: { text: string }) {
  return (
    <>
      {text.split(TOKEN).map((part, i) =>
        i % 2 === 1 ? (
          <mark key={i} className="rounded bg-primary/20 px-1 py-px font-medium text-primary">
            {part}
          </mark>
        ) : (
          <span key={i}>{part}</span>
        ),
      )}
    </>
  );
}

/** Paste a log line, see exactly what would be removed before anything leaves. */
export function RedactionTester({ redactOn }: { redactOn: boolean }) {
  const [text, setText] = useState(SAMPLE);
  const [result, setResult] = useState<RedactPreview | null>(null);
  const run = useMutation({ mutationFn: (t: string) => api.redactPreview(t), onSuccess: setResult });
  const total = result?.findings.reduce((n, f) => n + f.count, 0) ?? 0;

  return (
    <Card id="redaction-tester" className="scroll-mt-20">
      <div className="flex items-start gap-3 border-b px-4 py-3">
        <ScanSearch className="mt-0.5 size-4 text-muted-foreground" />
        <div>
          <h2 className="text-sm font-semibold">Redaction tester</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">
            Paste text to see what the filter removes before anything is sent. Nothing you type here is stored{redactOn ? "" : "; note redaction is currently off, so real sends would NOT be filtered"}.
          </p>
        </div>
      </div>
      <div className="grid gap-4 p-4 lg:grid-cols-2">
        <div className="grid min-w-0 gap-2">
          <label htmlFor="redact-input" className="text-xs font-medium text-muted-foreground">
            Input
          </label>
          <Textarea
            id="redact-input"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && text.trim()) run.mutate(text);
            }}
            spellCheck={false}
            className="min-h-44 font-mono text-[12px] leading-relaxed"
            placeholder="Paste a log excerpt…"
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" onClick={() => run.mutate(text)} disabled={!text.trim() || run.isPending}>
              {run.isPending ? <Loader2 className="animate-spin" /> : <ScanSearch />} Preview redaction
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setText("");
                setResult(null);
              }}
            >
              <Eraser /> Clear
            </Button>
            <span className="text-[11px] text-muted-foreground">or Ctrl+Enter</span>
          </div>
          {run.error && <p className="text-sm text-critical">{errorMessage(run.error)}</p>}
        </div>
        <div className="grid min-w-0 content-start gap-2" aria-live="polite">
          <span className="text-xs font-medium text-muted-foreground">What would be sent</span>
          {result ? (
            <>
              <pre data-testid="redaction-output" className="max-h-72 min-h-44 overflow-auto rounded-md border bg-muted/30 p-3 font-mono text-[12px] leading-relaxed break-words whitespace-pre-wrap">
                <Highlighted text={result.redacted} />
              </pre>
              <div className="flex flex-wrap items-center gap-1.5" data-testid="redaction-findings">
                {result.findings.length ? (
                  <>
                    <span className="mr-1 text-xs text-muted-foreground">
                      {total} item{total === 1 ? "" : "s"} removed:
                    </span>
                    {result.findings.map((f) => (
                      <Badge key={f.kind} variant="default" className="font-mono">
                        {f.kind} × {f.count}
                      </Badge>
                    ))}
                  </>
                ) : (
                  <span className="text-xs text-success">Nothing sensitive found in this text.</span>
                )}
              </div>
            </>
          ) : (
            <div className="flex min-h-44 items-center justify-center rounded-md border border-dashed p-4 text-center text-xs text-muted-foreground">Press “Preview redaction” to see the filtered text here.</div>
          )}
        </div>
      </div>
    </Card>
  );
}
