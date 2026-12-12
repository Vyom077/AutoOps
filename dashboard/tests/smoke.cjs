/**
 * Playwright smoke test against a running dashboard in mock mode (a production build made with
 * `npm run build:mock` is recommended). It covers the whole product surface:
 *
 *   - login flow (redirect with ?next, wrong password, rate limit, success) and logout
 *   - every page renders (headings, no page/console errors)
 *   - the Add-project wizard end to end (pick, review, connect, safety, repository, readiness, test incident)
 *   - the readiness checklist: fail, fix with "Connect AutoOps", re-check, badge on the project card
 *   - Data & privacy: banner, destinations, last calls, redaction tester; Settings LLM mode
 *   - incident sources (log_watch / health_probe), hidden bookkeeping labels, the PR link
 *   - the first-run empty state
 *   - layout regressions: no horizontal overflow for the incident timeline, the wizard and privacy pages
 *
 *   BASE_URL=http://localhost:8000 node tests/smoke.cjs [--screenshots]
 *
 * Uses the globally installed `playwright` package (no browser download needed).
 * Note: the mock keeps its state in memory, so flows that need state use client-side navigation.
 */
const { chromium } = require("playwright");
const path = require("path");
const fs = require("fs");

const BASE = (process.env.BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const SHOTS = process.argv.includes("--screenshots");
const OUT = path.join(__dirname, "..", "screenshots");

const PAGES = [
  { path: "/", heading: "Overview", shot: "overview" },
  { path: "/incidents", heading: "Incidents", shot: "incidents" },
  { path: "/services", heading: "Services", shot: "services" },
  { path: "/knowledge", heading: "Knowledge base", shot: "knowledge" },
  { path: "/chaos", heading: "Chaos Lab", shot: "chaos-lab" },
  { path: "/projects", heading: "Projects", shot: "projects" },
  { path: "/projects/demo-target", heading: "demo-target", shot: "project-editor" },
  { path: "/projects/new", heading: "Add a project" },
  { path: "/projects/new/manual", heading: "Onboard a project" },
  { path: "/audit", heading: "Audit log", shot: "audit" },
  { path: "/privacy", heading: "Data & privacy", shot: "privacy" },
  { path: "/settings", heading: "Settings", shot: "settings" },
];

const failures = [];
const ok = (m) => console.log(`ok   ${m}`);
const bad = (m) => {
  failures.push(m);
  console.log(`FAIL ${m}`);
};

/** Waits for something; records a failure instead of throwing so later checks still run. */
async function check(label, fn) {
  try {
    await fn();
    ok(label);
    return true;
  } catch (e) {
    bad(`${label}: ${String(e.message || e).split("\n")[0]}`);
    return false;
  }
}

/** No horizontal page scroll and nothing poking out of the viewport (unless clipped by a scroll container). */
/** Runs one step of a long check and names it in the failure message. */
const at = (n, fn) => Promise.resolve().then(fn).catch((e) => { throw new Error(`step ${n}: ${String(e.message).split("\n")[0]}`); });

async function noOverflow(page, label, widths = [820, 1100, 1440]) {
  const before = page.viewportSize();
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(250);
    const problems = await page.evaluate(() => {
      const vw = document.documentElement.clientWidth;
      const out = [];
      if (document.documentElement.scrollWidth > vw + 1) out.push(`page scrolls horizontally (${document.documentElement.scrollWidth} > ${vw})`);
      document.querySelectorAll("main *").forEach((e) => {
        const r = e.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) return;
        if (r.right <= vw + 1 && r.left >= -1) return;
        let a = e.parentElement;
        while (a && a !== document.body) {
          const o = getComputedStyle(a).overflowX;
          if (o === "auto" || o === "scroll" || o === "hidden" || o === "clip") return;
          a = a.parentElement;
        }
        out.push(`${e.tagName.toLowerCase()}.${String(e.className).split(" ").slice(0, 3).join(".")}`);
      });
      return out.slice(0, 4);
    });
    if (problems.length) bad(`${label}: overflow at ${width}px: ${problems.join(", ")}`);
    else ok(`${label} fits at ${width}px`);
  }
  await page.setViewportSize(before);
}

(async () => {
  if (SHOTS) fs.mkdirSync(OUT, { recursive: true });
  const shot = async (page, name, full = true) => {
    if (!SHOTS) return;
    await page.waitForTimeout(400);
    await page.screenshot({ path: path.join(OUT, `${name}.png`), fullPage: full });
  };
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  page.on("pageerror", (e) => failures.push(`${page.url()} pageerror: ${e.message}`));
  page.on("console", (m) => {
    // the mock answers 401 (not authenticated) before sign-in: that is the expected redirect trigger
    if (m.type() === "error" && !/status of 401|status of 429/.test(m.text())) failures.push(`${page.url()} console: ${m.text()}`);
  });
  const heading = (name, opts = {}) => page.getByRole("heading", { name, exact: opts.exact ?? true }).first();
  const click = (name, role = "button") => page.getByRole(role, { name }).first().click();

  /* ------------------------------------------------------------ 1. login flow */
  await page.goto(BASE + "/?mock=1", { waitUntil: "domcontentloaded" });
  await check("unauthenticated visit redirects to /login with ?next", async () => {
    await page.waitForURL(/\/login\?next=/, { timeout: 15000 });
    await heading("Sign in to AutoOps").waitFor({ timeout: 10000 });
    if (!decodeURIComponent(page.url()).includes("next=/")) throw new Error("next param missing: " + page.url());
  });
  await check("login shows the demo-mode hint and where to find the password", async () => {
    await page.getByTestId("mock-login-hint").waitFor({ timeout: 8000 });
    await page.getByText("/data/admin-password").first().waitFor({ timeout: 3000 });
    await page.getByText("printed at the end of the installer output").waitFor({ timeout: 3000 });
  });
  await shot(page, "login");
  await check("wrong password shows an error", async () => {
    await page.getByLabel("Admin password").fill("nope");
    await click("Sign in");
    await page.getByRole("alert").filter({ hasText: "isn't right" }).waitFor({ timeout: 8000 });
  });
  await shot(page, "login-wrong-password");
  await check("repeated failures show the rate-limit message with a countdown", async () => {
    for (let i = 0; i < 4; i++) {
      await page.getByLabel("Admin password").fill("nope" + i);
      await click("Sign in");
      await page.waitForTimeout(450);
    }
    await page.getByRole("alert").filter({ hasText: "Too many attempts" }).waitFor({ timeout: 8000 });
    await page.getByRole("button", { name: /Wait \d+s/ }).waitFor({ timeout: 3000 });
  });
  await shot(page, "login-rate-limited");
  await check("login works after the lock expires and returns to the target", async () => {
    await page.getByRole("button", { name: /Wait \d+s/ }).waitFor({ state: "detached", timeout: 30000 });
    await page.getByLabel("Admin password").fill("demo");
    await click("Sign in");
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 10000 });
    await heading("Overview").waitFor({ timeout: 15000 });
  });

  /* ------------------------------------------------------------ 2. every page */
  for (const p of PAGES) {
    await page.goto(BASE + p.path + (p.path.includes("?") ? "&" : "?") + "mock=1", { waitUntil: "domcontentloaded" });
    await check(p.path, () => heading(p.heading).waitFor({ timeout: 15000 }));
    if (SHOTS && p.shot) {
      await page.waitForTimeout(2500);
      await page.screenshot({ path: path.join(OUT, `${p.shot}.png`), fullPage: true });
    }
  }
  await check("sidebar footer shows Lite and the LLM mode", async () => {
    await page.goto(BASE + "/?mock=1", { waitUntil: "domcontentloaded" });
    await page.locator("aside").getByText("Lite").first().waitFor({ timeout: 15000 });
    await page.locator("aside").getByText(/LLM: OpenAI|LLM off/).first().waitFor({ timeout: 5000 });
  });

  /* ------------------------------------------------------------ 3. incident detail + timeline layout */
  await page.goto(BASE + "/?mock=1", { waitUntil: "domcontentloaded" });
  const link = page.locator('a[href^="/incidents/"]', { hasText: "Redis memory" }).first();
  await link.waitFor({ timeout: 15000 });
  await link.click();
  await page.getByText("Agent graph").first().waitFor({ timeout: 15000 });
  await page.getByRole("button", { name: /Approve/ }).first().waitFor({ timeout: 15000 });
  ok("/incidents/[id] (approval visible)");

  // layout regression: nothing inside the timeline card may spill out of it (it used to overlap
  // the root-cause column when a long log line stretched an unconstrained grid)
  await page.getByRole("heading", { name: "Live agent timeline" }).waitFor({ timeout: 15000 });
  await page.waitForTimeout(1500);
  for (const width of [1100, 1343, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(400);
    for (const b of await page.locator("button:has(svg.lucide-chevron-right)").all()) await b.click({ timeout: 300 }).catch(() => {});
    const spill = await page.evaluate(() => {
      const h = [...document.querySelectorAll("h3")].find((e) => e.textContent.includes("Live agent timeline"));
      let card = h;
      while (card && !String(card.className).includes("rounded")) card = card.parentElement;
      const box = card.getBoundingClientRect();
      let n = 0;
      card.querySelectorAll("*").forEach((e) => {
        const r = e.getBoundingClientRect();
        if (r.width > 0 && r.right > box.right + 1) n++;
      });
      return n;
    });
    if (spill) bad(`incident timeline: ${spill} element(s) overflow the card at ${width}px`);
    else ok(`timeline fits its card at ${width}px`);
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
  if (SHOTS) {
    await page.waitForTimeout(1500);
    await page.screenshot({ path: path.join(OUT, "incident-awaiting-approval.png"), fullPage: true });
  }
  await check("incident header shows its source", () => page.getByText("Alertmanager").first().waitFor({ timeout: 5000 }));
  if (SHOTS) {
    await page.getByRole("button", { name: /Approve/ }).first().click();
    await page.waitForTimeout(12000);
    await page.screenshot({ path: path.join(OUT, "incident-resolved.png"), fullPage: true });
  }

  /* ------------------------------------------------------------ 4. incident sources, hidden labels, PR link */
  await page.goto(BASE + "/incidents?mock=1", { waitUntil: "domcontentloaded" });
  await check("incidents list shows Log watch and Health probe sources", async () => {
    await page.getByText("Error burst in demo-target-api logs").first().waitFor({ timeout: 15000 });
    await page.getByText("health probe failing").first().waitFor({ timeout: 5000 });
    await page.getByText("Log watch").locator("visible=true").first().waitFor({ timeout: 5000 });
    await page.getByText("Health probe").locator("visible=true").first().waitFor({ timeout: 5000 });
  });
  await check("source filter narrows the list", async () => {
    await page.getByRole("combobox", { name: "Filter by source" }).click();
    await page.getByRole("option", { name: "Log watch" }).click();
    await page.waitForTimeout(300);
    const titles = await page.locator("tbody tr a").allTextContents();
    if (!titles.length || titles.some((t) => !t.includes("Error burst"))) throw new Error("unexpected rows: " + titles.join(" | "));
  });
  await shot(page, "incidents-sources");
  await check("log_watch incident header shows the Log watch badge", async () => {
    await page.locator("tbody tr a").first().click();
    await page.getByText("Agent graph").first().waitFor({ timeout: 15000 });
    await page.locator("h1").first().waitFor();
    await page.getByTitle(/Built-in detector: a burst of error lines/).first().waitFor({ timeout: 5000 });
  });
  await page.goto(BASE + "/incidents?mock=1&q=fix%20PR%20%2338", { waitUntil: "domcontentloaded" });
  await check("PR incident hides bookkeeping labels and links the pull request", async () => {
    await page.locator('a[href^="/incidents/"]', { hasText: "fix PR #38" }).first().click();
    await page.getByRole("heading", { name: "Alert details" }).waitFor({ timeout: 15000 });
    const card = page.locator("div", { has: page.getByRole("heading", { name: "Alert details" }) }).last();
    const text = await card.innerText();
    for (const hidden of ["pr_image_id", "pr_checked_at", "pr_merge_noted", "pr_closed_noted", "chaos_run_id"]) {
      if (text.includes(hidden)) throw new Error(`${hidden} is visible`);
    }
    const a = page.locator('a[href="https://github.com/Vyom077/autoops/pull/38"]').filter({ hasText: "github.com" });
    await a.first().waitFor({ timeout: 3000 });
  });
  await shot(page, "incident-pr-labels");

  /* ------------------------------------------------------------ 5. Add-project wizard end to end */
  await page.goto(BASE + "/projects/new?mock=1", { waitUntil: "domcontentloaded" });
  const wizardStep = async (title, shotName) => {
    await heading(title).waitFor({ timeout: 15000 });
    await page.waitForTimeout(250);
    await noOverflow(page, `wizard "${title}"`, shotName === "wizard-6-readiness" ? [820, 1100, 1440] : [820, 1440]);
    await shot(page, shotName);
  };
  await check("wizard step 1: pick a Compose project", async () => {
    await heading("Add a project").waitFor({ timeout: 15000 });
    await page.getByRole("radio", { name: /blog/ }).waitFor({ timeout: 10000 });
    await page.getByText("3 containers running").waitFor({ timeout: 3000 });
    const done = page.getByRole("radio", { name: /demo-target/ });
    // the list of added projects may arrive a moment after the Compose projects: wait for it
    await page.waitForFunction(() => [...document.querySelectorAll('[role=radio]')].find((e) => /demo-target/.test(e.textContent || ""))?.hasAttribute("disabled"), null, { timeout: 8000 }).catch(() => {});
    if (!(await done.isDisabled())) throw new Error("an already added project should not be selectable");
    await wizardStep("Pick a running Compose project", "wizard-1-pick");
    await page.getByRole("radio", { name: /blog/ }).click();
  });
  await check("wizard step 2: review services and suggested health URLs", async () => {
    await click(/Read services/);
    await wizardStep("Review the detected services", "wizard-2-review");
    if ((await page.locator('input[aria-label^="Service name"]').count()) !== 3) throw new Error("expected 3 detected services");
    await click(/Fill suggested health URLs/);
    const v = await page.locator('input[aria-label="Health URL of caddy"]').inputValue();
    if (!v.startsWith("http://blog-caddy")) throw new Error("suggestion not applied: " + v);
  });
  await check("wizard step 3: connect (explanation, networks, join)", async () => {
    await click(/Save and continue/);
    await heading("Connect AutoOps to the project's network").waitFor({ timeout: 15000 });
    await page.getByText("AutoOps joins your project's network; your containers are not changed.").waitFor({ timeout: 8000 });
    await page.getByText("blog_default").waitFor({ timeout: 8000 });
    await page.getByText("Not connected").first().waitFor({ timeout: 3000 });
    await shot(page, "wizard-3-connect");
    await click(/Connect AutoOps to/);
    await page.getByText("Connected", { exact: true }).first().waitFor({ timeout: 8000 });
    await wizardStep("Connect AutoOps to the project's network", "wizard-3-connect-joined");
  });
  await check("wizard step 4: safety template and mode", async () => {
    await click(/^Continue/);
    await wizardStep("Choose how much AutoOps may do alone", "wizard-4-safety");
    await page.getByRole("radio", { name: /Safe auto-fix/ }).click();
    await page.getByRole("radiogroup", { name: "Mode for this project" }).getByRole("radio", { name: "autonomous" }).click();
    await page.getByText("restart_container").first().waitFor({ timeout: 3000 });
    await click(/Save policy/);
  });
  await check("wizard step 5: repository (write-only token)", async () => {
    await wizardStep("Link the code repository (optional)", "wizard-5-repo");
    await page.getByLabel("Repository URL").fill("https://gitlab.example.org/acme/blog");
    // a host without "github"/"gitlab" in it needs an explicit provider; here it is "gitlab"
    await page.locator("#w-provider").waitFor({ timeout: 3000 });
    const opts = await page.locator("#w-provider option").allTextContents();
    for (const o of ["Auto-detect", "GitHub", "GitLab"]) if (!opts.includes(o)) throw new Error("provider option missing: " + o);
    await page.getByText("Detected: GitLab").first().waitFor({ timeout: 3000 });
    await page.getByLabel("GitLab token").fill("glpat-exampletoken1234567890");
    await page.getByLabel("Repository URL").fill("https://github.com/acme/blog");
    await page.getByText("Detected: GitHub").first().waitFor({ timeout: 3000 });
    await page.getByLabel("GitHub token").fill("ghp_exampletoken1234567890");
    // earlier toasts can stack over the footer buttons: dismiss them
    await page.addStyleTag({ content: "[data-sonner-toaster]{display:none !important}" });
    await click(/Save repository/);
  });
  await check("wizard step 6: readiness checklist is all green", async () => {
    await wizardStep("Check readiness and try it", "wizard-6-readiness");
    await page.locator('[data-check="network_reachable"][data-status="ok"]').waitFor({ timeout: 10000 });
    await page.locator('[data-check="repository"][data-status="ok"]').waitFor({ timeout: 5000 });
    await page.getByText(/10\/10 ready/).first().waitFor({ timeout: 5000 });
  });
  await check("wizard: Finish opens the project page with the readiness card", async () => {
    await click("Finish");
    await page.waitForURL(/\/projects\/view\?name=blog/, { timeout: 10000 });
    await heading("blog").waitFor({ timeout: 10000 });
    await page.getByTestId("readiness-card").waitFor({ timeout: 10000 });
  });
  await check("test incident: navigates to the incident and shows the Test incident badge", async () => {
    await click(/Send a test incident/);
    await page.waitForURL(/\/incidents\/view\?id=[0-9a-f-]{8,}/, { timeout: 10000 });
    await page.getByText("Test incident", { exact: true }).first().waitFor({ timeout: 10000 });
    await page.getByText("Agent graph").first().waitFor({ timeout: 10000 });
    const detail = await page.locator("body").innerText();
    if (/\btest=true/.test(detail)) throw new Error("internal label test=true is visible");
    await page.waitForTimeout(3000);
  });
  await shot(page, "incident-test");

  /* ------------------------------------------------------------ 6. readiness: fail, fix, badge */
  await page.goto(BASE + "/projects/ledger?mock=1", { waitUntil: "domcontentloaded" });
  await check("project page shows a failing readiness check with a fix action", async () => {
    await page.getByTestId("readiness-card").waitFor({ timeout: 15000 });
    await page.locator('[data-check="network_reachable"][data-status="fail"]').waitFor({ timeout: 10000 });
    await page.getByText("How to fix:").first().waitFor({ timeout: 3000 });
    await page.getByRole("button", { name: "Connect AutoOps" }).waitFor({ timeout: 3000 });
  });
  await noOverflow(page, "project page with readiness card");
  await shot(page, "readiness-card");
  await check("Connect AutoOps fixes the check, Re-check keeps it green, badge updates", async () => {
    await click("Connect AutoOps");
    await page.locator('[data-check="network_reachable"][data-status="ok"]').waitFor({ timeout: 10000 });
    await click("Re-check");
    await page.locator('[data-check="network_reachable"][data-status="ok"]').waitFor({ timeout: 10000 });
    await page.getByText(/\d+\/10 ready/).first().waitFor({ timeout: 5000 });
  });
  await shot(page, "readiness-fixed");
  await check("project cards show the x/y ready badge", async () => {
    await page.getByRole("link", { name: "Projects", exact: true }).first().click();
    await heading("Projects").waitFor({ timeout: 10000 });
    // one badge per project card (demo-target and ledger)
    await page.getByText(/\d+\/\d+ ready/).nth(1).waitFor({ timeout: 10000 });
  });
  await shot(page, "projects-readiness");

  /* ------------------------------------------------------------ 7. Data & privacy + Settings */
  await check("Data & privacy page: banner, destinations, calls", async () => {
    await page.getByRole("link", { name: "Data & privacy" }).first().click();
    await heading("Data & privacy").waitFor({ timeout: 10000 });
    await page.getByTestId("egress-banner").waitFor({ timeout: 10000 });
    await page.getByRole("heading", { name: "Destinations" }).waitFor({ timeout: 5000 });
    for (const n of ["OpenAI", "GitHub", "Slack"]) await page.getByRole("cell", { name: n }).first().waitFor({ timeout: 3000 });
    await page.getByRole("heading", { name: "Recent outbound calls" }).waitFor({ timeout: 3000 });
    if ((await page.locator("tbody tr").count()) < 5) throw new Error("expected destination and call rows");
  });
  await check("redaction tester highlights what is removed", async () => {
    await click("Preview redaction");
    await page.getByTestId("redaction-output").waitFor({ timeout: 8000 });
    const out = await page.getByTestId("redaction-output").innerText();
    if (!out.includes("[REDACTED:") || out.includes("hunter2") || out.includes("s3cr3tPassw0rd")) throw new Error("secrets not redacted: " + out.slice(0, 120));
    await page.getByTestId("redaction-findings").getByText(/api_key|password/).first().waitFor({ timeout: 3000 });
  });
  await noOverflow(page, "privacy page");
  await shot(page, "privacy-tester");
  await check("Settings: local mode shows base URL and API style; Off shows the green banner", async () => {
    await page.getByRole("link", { name: "Settings", exact: true }).first().click();
    await heading("Settings").waitFor({ timeout: 10000 });
    await page.getByRole("radio", { name: /Local model/ }).click();
    await page.getByLabel("Base URL").fill("http://ollama:11434/v1");
    await page.getByText("API style").first().waitFor({ timeout: 3000 });
    await shot(page, "settings-llm-local");
    await page.getByRole("radio", { name: /^Off/ }).click();
    await page.getByText("Nothing leaves your network.", { exact: false }).first().waitFor({ timeout: 3000 });
    await shot(page, "settings-llm-off");
    await click("Save settings");
    await page.getByText("Settings saved").first().waitFor({ timeout: 8000 });
  });
  await check("Data & privacy turns green with AI mode Off", async () => {
    await page.getByRole("link", { name: "Data & privacy" }).first().click();
    await heading("Data & privacy").waitFor({ timeout: 10000 });
    const banner = page.getByTestId("egress-banner");
    await banner.waitFor({ timeout: 10000 });
    await page.waitForFunction(() => document.querySelector('[data-testid="egress-banner"]')?.getAttribute("data-tone") === "success", null, { timeout: 8000 });
    const t = await banner.innerText();
    if (!/AI mode is\s+Off/.test(t)) throw new Error("banner text: " + t);
  });
  await shot(page, "privacy-off");

  await check("Settings: GitLab token field and Observe mode exist", async () => {
    await page.getByRole("link", { name: "Settings", exact: true }).first().click();
    await heading("Settings").waitFor({ timeout: 10000 });
    await page.locator("#gl").waitFor({ timeout: 5000 });
    await page.getByText("from the dashboard").first().waitFor({ timeout: 3000 });
    await page.getByText("GitLab token").first().waitFor({ timeout: 3000 });
    await page.getByText("Safest way to start.").first().click();
    await page.getByText(/Watches and proposes, never acts/).first().waitFor({ timeout: 3000 });
    // top-bar switch offers all three modes
    const radios = await page.locator('[aria-label="Operating mode"] [role=radio]').allTextContents();
    for (const m of ["Observe", "Approval", "Autonomous"]) if (!radios.some((r) => r.includes(m))) throw new Error("top bar mode missing: " + m);
    await page.locator("#gl").fill("glpat-abcdefghijklmnopqrst");
    await click("Save settings");
    await page.getByText("Settings saved").first().waitFor({ timeout: 8000 });
  });
  await check("Settings: three LLM provider cards, per-job models, fallback warning, key test", async () => {
    await page.getByRole("link", { name: "Settings", exact: true }).first().click();
    await at(1, () => heading("Settings").waitFor({ timeout: 10000 }));
    await page.getByRole("radio", { name: /^Hosted/ }).click();
    for (const p of ["openai", "anthropic", "gemini"]) await page.getByTestId(`provider-${p}`).waitFor({ timeout: 5000 });
    await at(2, () => page.getByTestId("role-table").waitFor({ timeout: 5000 }));
    // a job pointed at a provider that has no key says who answers instead
    await page.getByRole("combobox", { name: "Code model provider" }).click();
    await page.getByRole("option", { name: /^Claude/ }).click();
    await at(3, () => page.getByTestId("role-code").getByText(/No Anthropic \(Claude\) key: OpenAI answers instead/).waitFor({ timeout: 3000 }));
    const preset = await page.locator("#model-code").inputValue();
    if (preset !== "claude-opus-5-5") throw new Error("code model preset for Claude: " + preset);
    // add the Claude and Gemini keys: the warning goes away
    await page.locator("#key-anthropic").fill("  sk-ant-demo-key-1234567890  ");
    await page.locator("#key-gemini").fill("AIzaDemoKey1234567890abcdef");
    await page.getByRole("combobox", { name: "Fast model provider" }).click();
    await page.getByRole("option", { name: /^Gemini/ }).click();
    if ((await page.locator("#model-fast").inputValue()) !== "gemini-3.5-flash-lite") throw new Error("fast model preset for Gemini");
    // Claude has no embeddings API: the table says so and who embeds instead
    await page.getByRole("combobox", { name: "Embeddings provider" }).click();
    await page.getByRole("option", { name: /^Claude/ }).click();
    await at(4, () => page.getByTestId("role-embed").getByText(/no embeddings API/i).first().waitFor({ timeout: 3000 }));
    // ...and, OpenAI (which has a key and embeddings) embeds instead
    await at(5, () => page.getByTestId("role-embed").getByText(/using OpenAI instead/).first().waitFor({ timeout: 3000 }));
    await click("Save settings");
    await at(6, () => page.getByText("Settings saved").first().waitFor({ timeout: 8000 }));
    await at(7, () => page.getByTestId("provider-anthropic").getByText(/from the dashboard/).first().waitFor({ timeout: 5000 }));
    await shot(page, "settings-llm-providers");
    // per-provider connection test with a plain result and the models the key can use
    await page.getByTestId("provider-anthropic").getByRole("button", { name: "Test connection" }).click();
    await at(8, () => page.getByTestId("test-anthropic").getByText(/Works/).waitFor({ timeout: 8000 }));
    await at(9, () => page.getByTestId("test-anthropic").getByText(/models/).first().waitFor({ timeout: 3000 }));
    // the sidebar names the providers in use
    await at(10, () => page.locator("aside").getByText(/LLM: .*Claude/).first().waitFor({ timeout: 8000 }));
  });
  await noOverflow(page, "settings LLM section");
  await check("Data & privacy lists Claude and Gemini as separate destinations", async () => {
    await page.getByRole("link", { name: "Data & privacy" }).first().click();
    await heading("Data & privacy").waitFor({ timeout: 10000 });
    for (const n of ["Anthropic (Claude)", "Google Gemini"]) await page.getByRole("cell", { name: n }).first().waitFor({ timeout: 5000 });
    await page.getByText("generativelanguage.googleapis.com").first().waitFor({ timeout: 3000 });
  });
  await check("project editor: provider select in the Repository section", async () => {
    await page.goto(BASE + "/projects/demo-target?mock=1", { waitUntil: "domcontentloaded" });
    await heading("demo-target").waitFor({ timeout: 15000 });
    await page.locator("#p-provider").waitFor({ timeout: 8000 });
    await page.getByRole("button", { name: "observe" }).first().waitFor({ timeout: 3000 });
  });

  /* ------------------------------------------------------------ 7b. deploy a merged fix */
  const modeRadio = (name) => page.locator('[aria-label="Operating mode"]').getByRole("radio", { name: new RegExp(name) }).first();
  await page.goto(BASE + "/incidents?mock=1&q=fix%20PR%20%2344", { waitUntil: "domcontentloaded" });
  await check("open fix PR: AutoOps says it checks automatically; no deploy button before the merge", async () => {
    await page.locator('a[href^="/incidents/"]', { hasText: "fix PR #44" }).first().click();
    await page.getByTestId("pr-card").waitFor({ timeout: 15000 });
    await page.getByTestId("pr-auto-check").getByText(/checks this automatically/).waitFor({ timeout: 5000 });
    await page.getByTestId("pr-auto-check").getByText(/last checked/).waitFor({ timeout: 3000 });
    if (await page.getByTestId("deploy-button").count()) throw new Error("deploy button shown before the merge");
  });
  await shot(page, "incident-pr-open");
  await check("merge detected: card shows who / when / commit and a Deploy button", async () => {
    await page.getByTestId("pr-check-now").click();
    await page.getByTestId("pr-merged-info").getByText(/commit/).waitFor({ timeout: 8000 });
    await page.getByTestId("deploy-button").waitFor({ timeout: 8000 });
    await page.waitForFunction(() => document.querySelector('[data-testid="deploy-button"]')?.hasAttribute("disabled") === false, null, { timeout: 8000 });
  });
  await check("Observe mode disables the button and says why; Autonomous re-enables it", async () => {
    await modeRadio("Observe").click();
    await page.waitForFunction(() => document.querySelector('[data-testid="deploy-button"]')?.getAttribute("data-reason") === "observe", null, { timeout: 8000 });
    await page.getByTestId("deploy-reason").getByText(/Observe mode never acts/).waitFor({ timeout: 3000 });
    await modeRadio("Autonomous").click();
    await page.waitForFunction(() => document.querySelector('[data-testid="deploy-button"]')?.hasAttribute("disabled") === false, null, { timeout: 8000 });
  });
  await check("confirm dialog states exactly what will happen", async () => {
    await page.getByTestId("deploy-button").click();
    const d = page.getByTestId("deploy-dialog");
    await d.waitFor({ timeout: 5000 });
    for (const t of ["Fetch the merged source", "Build the image", "Replace the container", "Health check and verification", "Automatic rollback is ON"]) await d.getByText(t).first().waitFor({ timeout: 3000 });
    await d.getByText("demo-target-api").first().waitFor({ timeout: 3000 });
  });
  await check("confirming opens the full-screen console with the step rail and a live log", async () => {
    await page.getByTestId("deploy-confirm").click();
    await page.waitForURL(/\/deployments\/view\?id=[^/]+$/, { timeout: 10000 });
    await page.getByTestId("deploy-console").waitFor({ timeout: 10000 });
    if ((await page.locator('a[href="/projects"]').count()) !== 0) throw new Error("the sidebar is still visible: the console should own the screen");
    const steps = await page.locator('[data-testid="deploy-steps"] [data-step]').evaluateAll((els) => els.map((e) => e.getAttribute("data-step")));
    if (steps.join(",") !== "preflight,fetch,build,replace,health,verify") throw new Error("steps: " + steps.join(","));
    await page.getByTestId("deploy-log").getByText("==> Build the image").waitFor({ timeout: 15000 });
    await page.getByTestId("deploy-status").getByText("Deploying").waitFor({ timeout: 5000 }).catch(() => {});
  });
  await shot(page, "deployment-console-running", false);
  await check("console finishes: Succeeded, banner, every step done, controls work", async () => {
    await page.getByTestId("deploy-banner").getByText(/fix is deployed and the service is healthy/).waitFor({ timeout: 60000 });
    await page.getByTestId("deploy-status").getByText("Succeeded").waitFor({ timeout: 5000 });
    const states = await page.locator('[data-testid="deploy-steps"] [data-step]').evaluateAll((els) => els.map((e) => e.getAttribute("data-status")));
    if (!states.every((s) => s === "done")) throw new Error("steps: " + states.join(","));
    await page.getByTestId("deploy-log").getByText(/The incident is resolved/).waitFor({ timeout: 3000 });
    await page.getByTestId("deploy-wrap").click();
    await page.getByTestId("deploy-follow").click();
    if ((await page.getByTestId("deploy-commit").innerText()).length !== 8) throw new Error("short commit missing");
    await page.getByRole("button", { name: /Roll back/ }).waitFor({ timeout: 3000 });
  });
  await shot(page, "deployment-console", false);
  await check("console fits the screen on small and large windows", async () => {
    for (const width of [820, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(250);
      const over = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
      if (over) throw new Error(`horizontal scroll at ${width}px`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
  });
  await check("Back to incident: the fix is verified and the incident resolved", async () => {
    await page.getByRole("link", { name: /Back to incident/ }).click();
    await page.getByTestId("pr-card").getByText("Merged · verified").waitFor({ timeout: 10000 });
  });
  await check("Deployments page lists the deployment", async () => {
    await page.getByRole("link", { name: "Deployments", exact: true }).first().click();
    await heading("Deployments").waitFor({ timeout: 10000 });
    const row = page.getByTestId("deployments-table").locator("tbody tr").first();
    await row.getByText("Succeeded").waitFor({ timeout: 5000 });
    await row.getByText("api").first().waitFor({ timeout: 3000 });
  });
  await shot(page, "deployments");
  await check("a service without a deploy method: disabled button, reason, and a link to set it up", async () => {
    await page.locator('a[href="/incidents"]').first().click();
    await heading("Incidents").waitFor({ timeout: 10000 });
    await page.getByPlaceholder("Search title, alert, service…").fill("fix PR #45");
    await page.locator('a[href^="/incidents/"]', { hasText: "fix PR #45" }).first().click({ timeout: 10000 });
    await page.getByTestId("pr-card").waitFor({ timeout: 10000 });
    await page.getByTestId("pr-check-now").click();
    await page.waitForFunction(() => document.querySelector('[data-testid="deploy-button"]')?.getAttribute("data-reason") === "no_config", null, { timeout: 10000 });
    if (!(await page.getByTestId("deploy-button").isDisabled())) throw new Error("button should be disabled");
    await page.getByTestId("deploy-setup-link").click();
    await page.getByTestId("deploy-settings").waitFor({ timeout: 10000 });
    await page.getByTestId("deploy-service-web").waitFor({ timeout: 5000 });
  });
  await check("project editor: deploy method per service, fields per method, webhook token is write-only", async () => {
    const card = page.getByTestId("deploy-service-web");
    await card.getByTestId("deploy-method").click();
    await page.getByRole("option", { name: /Call my deploy webhook/ }).click();
    await card.getByTestId("deploy-webhook-url").fill("https://ci.example.com/hooks/deploy");
    await card.getByTestId("deploy-webhook-token").fill("hook-secret-1");
    await card.getByText(/POSTs the project, service and commit/).waitFor({ timeout: 3000 });
    await card.getByTestId("deploy-method").click();
    await page.getByRole("option", { name: /Build from the repository/ }).click();
    await card.getByText("Build context").waitFor({ timeout: 3000 });
    await card.getByText("Dockerfile", { exact: true }).waitFor({ timeout: 3000 });
    await card.getByTestId("deploy-method").click();
    await page.getByRole("option", { name: /Pull an image/ }).click();
    await card.getByTestId("deploy-image").waitFor({ timeout: 3000 });
    await card.getByTestId("deploy-method").click();
    await page.getByRole("option", { name: /Call my deploy webhook/ }).click();
    await click("Save changes");
    await page.getByText("Project saved").first().waitFor({ timeout: 8000 });
    const t = await page.getByTestId("deploy-service-web").getByTestId("deploy-webhook-token");
    if ((await t.inputValue()) !== "" ) throw new Error("the token must never come back");
    await t.waitFor({ timeout: 3000 });
    if (!(await t.getAttribute("placeholder"))?.includes("(set)")) throw new Error("token should show as set");
  });

  /* ------------------------------------------------------------ 8. first-run empty state */
  await check("Overview with no projects shows 'Add your first project'", async () => {
    for (const name of ["demo-target", "ledger"]) {
      await page.getByRole("link", { name: "Projects", exact: true }).first().click();
      await heading("Projects").waitFor({ timeout: 10000 });
      await page.getByRole("link", { name: new RegExp(name) }).first().click();
      await page.getByTestId("readiness-card").waitFor({ timeout: 10000 });
      await click(/Delete project/);
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete project" }).click();
      await page.waitForURL(/\/projects$/, { timeout: 10000 });
    }
    await page.getByRole("link", { name: /^Overview/ }).first().click();
    await heading("Add your first project").waitFor({ timeout: 10000 });
  });
  await shot(page, "first-run");
  await check("first-run call to action opens the wizard", async () => {
    await page.getByRole("link", { name: /Add your first project/ }).first().click();
    await heading("Add a project").waitFor({ timeout: 10000 });
  });

  /* ------------------------------------------------------------ 9. logout */
  await check("sign out returns to /login and protects the app", async () => {
    await page.getByRole("button", { name: "Account menu" }).click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await page.waitForURL(/\/login$/, { timeout: 10000 });
    await heading("Sign in to AutoOps").waitFor({ timeout: 10000 });
    await page.goto(BASE + "/incidents?mock=1", { waitUntil: "domcontentloaded" });
    await page.waitForURL(/\/login\?next=/, { timeout: 15000 });
  });

  await browser.close();
  if (failures.length) {
    console.error("\nFailures:\n" + failures.join("\n"));
    process.exit(1);
  }
  console.log("\nAll smoke checks passed.");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
