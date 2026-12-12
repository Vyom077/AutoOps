"use client";
import { Suspense, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertCircle, Eye, EyeOff, FlaskConical, KeyRound, Loader2, LogIn, ShieldCheck, TimerReset } from "lucide-react";
import { Logo } from "@/components/layout/logo";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { useAuth, useLogin } from "@/lib/auth";
import { ApiError } from "@/lib/api";
import { safeNext } from "@/lib/auth-events";
import { useDataSource } from "@/lib/datasource";

/** Seconds left until `until` (epoch ms); ticks twice a second while a lock is active. */
function useCountdown() {
  const [until, setUntil] = useState(0);
  const [now, setNow] = useState(0);
  useEffect(() => {
    if (!until) return;
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, [until]);
  const start = (seconds: number) => {
    setNow(Date.now());
    setUntil(Date.now() + seconds * 1000);
  };
  return { left: until ? Math.max(0, Math.ceil((until - now) / 1000)) : 0, start };
}

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const next = safeNext(params.get("next"));
  const { status } = useAuth();
  const { source } = useDataSource();
  const login = useLogin();
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [error, setError] = useState<{ kind: "wrong" | "limited" | "other"; text: string } | null>(null);
  const { left, start: startLock } = useCountdown();
  const input = useRef<HTMLInputElement>(null);
  const limited = left > 0;

  // already signed in (or no login needed): nothing to do here
  useEffect(() => {
    if (status === "authed" || status === "open") router.replace(next);
  }, [status, next, router]);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!password || limited || login.isPending) return;
    setError(null);
    login.mutate(password, {
      onSuccess: () => router.replace(next),
      onError: (err) => {
        if (err instanceof ApiError && err.status === 401) {
          setError({ kind: "wrong", text: "That password isn't right. Check it and try again." });
          setPassword("");
          input.current?.focus();
        } else if (err instanceof ApiError && err.status === 429) {
          startLock(err.retryAfter ?? 60);
          setError({ kind: "limited", text: "Too many attempts." });
        } else {
          setError({ kind: "other", text: err instanceof Error ? `Couldn't reach AutoOps: ${err.message}` : "Something went wrong." });
        }
      },
    });
  };

  return (
    <div className="relative flex min-h-svh items-center justify-center px-4 py-10">
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10 bg-[radial-gradient(60%_50%_at_50%_0%,color-mix(in_oklab,var(--primary)_14%,transparent),transparent)]" />
      <div className="w-full max-w-sm">
        <div className="mb-6 flex justify-center">
          <Logo />
        </div>
        <div className="rounded-xl border bg-card p-6 shadow-xl shadow-black/10">
          <h1 className="text-lg font-semibold tracking-tight">Sign in to AutoOps</h1>
          <p className="mt-1 text-sm text-muted-foreground">Your self-hosted on-call engineer for Docker Compose.</p>

          {source === "mock" && (
            <div className="mt-4 flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/10 p-2.5 text-xs text-warning" data-testid="mock-login-hint">
              <FlaskConical className="mt-0.5 size-3.5 shrink-0" />
              <span>
                <strong>Demo mode, simulated sign-in.</strong> There is no server: type the password <code className="rounded bg-warning/15 px-1 font-mono">demo</code>.
              </span>
            </div>
          )}

          <form onSubmit={submit} className="mt-5 space-y-3" noValidate>
            <div className="grid gap-1.5">
              <Label htmlFor="password">Admin password</Label>
              <div className="relative">
                <KeyRound className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input
                  id="password"
                  ref={input}
                  type={show ? "text" : "password"}
                  autoComplete="current-password"
                  autoFocus
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  aria-invalid={error?.kind === "wrong"}
                  aria-describedby={error ? "login-error" : "password-help"}
                  className="h-10 pr-10 pl-9"
                  placeholder="Enter the password"
                />
                <button
                  type="button"
                  onClick={() => setShow(!show)}
                  className="absolute top-1/2 right-2.5 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                  aria-label={show ? "Hide password" : "Show password"}
                >
                  {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            {error && (
              <div id="login-error" role="alert" className="flex items-start gap-2 rounded-lg border border-critical/30 bg-critical/8 p-2.5 text-sm text-critical">
                {error.kind === "limited" ? <TimerReset className="mt-0.5 size-4 shrink-0" /> : <AlertCircle className="mt-0.5 size-4 shrink-0" />}
                <span>
                  {error.text}
                  {error.kind === "limited" && (
                    <>
                      {" "}
                      {limited ? (
                        <>
                          You can try again in <strong className="tabular">{left}s</strong>.
                        </>
                      ) : (
                        "You can try again now."
                      )}
                    </>
                  )}
                </span>
              </div>
            )}

            <Button type="submit" className="h-10 w-full" disabled={!password || limited || login.isPending}>
              {login.isPending ? <Loader2 className="animate-spin" /> : <LogIn />} {limited ? `Wait ${left}s` : "Sign in"}
            </Button>
          </form>

          <div id="password-help" className="mt-5 rounded-lg border bg-muted/30 p-3 text-xs text-muted-foreground">
            <div className="mb-1.5 flex items-center gap-1.5 font-medium text-foreground">
              <ShieldCheck className="size-3.5 text-primary" /> First time? Where is the password?
            </div>
            <p>AutoOps generated one on first start. You can find it:</p>
            <ul className="mt-1.5 list-disc space-y-1 pl-4">
              <li>printed at the end of the installer output,</li>
              <li>
                in the container log: <code className="font-mono text-foreground/80">docker logs autoops</code>,
              </li>
              <li>
                in the file <code className="font-mono text-foreground/80">/data/admin-password</code> inside the <code className="font-mono text-foreground/80">autoops</code> container.
              </li>
            </ul>
            <p className="mt-1.5">If you set <code className="font-mono text-foreground/80">AUTOOPS_ADMIN_PASSWORD</code> yourself, use that.</p>
          </div>
        </div>
        <div className="mt-4 flex items-center justify-center gap-2 text-[11px] text-muted-foreground">
          <Badge variant="muted">Self-hosted</Badge> Your data stays on your server.
        </div>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={null}>
      <LoginForm />
    </Suspense>
  );
}
