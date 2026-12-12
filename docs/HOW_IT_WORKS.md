# How AutoOps works: a guide for people new to Docker, `make` and on-call

You do not need any background. Read top to bottom once; later use it as a reference.
(The diagrams are [Mermaid](https://mermaid.js.org/): GitHub draws them automatically.)

---

## 1. The idea in one minute

A company runs its software as **containers** (small isolated programs: a website, an API, a
database, a cache). When one breaks at 3 a.m., a human engineer ("on-call") wakes up, looks at
logs, finds the cause and fixes it.

**AutoOps is that engineer, as software.** It sits next to your containers and:

1. **notices** something broke,
2. **investigates** (logs, metrics, recent changes, past similar incidents),
3. **decides** the root cause,
4. **fixes** it if the fix is safe, **asks you** if it is risky, or **opens a GitHub pull request**
   if the bug is in your own code,
5. **checks** that it is really fixed, and
6. **writes a report** (a "postmortem") so the next time is faster.

Your data stays in your network: AutoOps runs on your machine, stores everything in its own
volume, and only talks outside if you allow it (an LLM provider, GitHub / GitLab, Slack).

```mermaid
flowchart LR
    A[Something breaks] --> B[AutoOps notices]
    B --> C[Agents investigate]
    C --> D[Root cause]
    D --> E{What kind of fix?}
    E -->|safe, e.g. restart| F[Fix automatically]
    E -->|risky| G[Ask a human]
    E -->|bug in your code| H[Open a GitHub pull request]
    F --> I[Verify it works]
    G --> I
    H --> J[Human merges + deploys] --> I
    I --> K[Postmortem saved]
```

---

## 2. Words you will see

| Word | Plain meaning |
|---|---|
| **Container** | One running program in its own box (made by Docker). |
| **Image** | The recipe/package a container is started from. Rebuilding an image = packaging the code again. |
| **Docker Compose** | A file (`docker-compose.yml`) that says "run these containers together". A group of them is a **Compose project**. |
| **Volume** | A folder that survives when a container is deleted. AutoOps keeps its data in the volume `autoops-data`. |
| **Network** | A private virtual LAN between containers. Containers can reach each other by name only if they share one. |
| **Incident** | One problem AutoOps is working on (many alerts about the same thing are grouped into one). |
| **Alert** | A signal that something is wrong (container died, error burst in logs, health check failing...). |
| **Root cause** | *Why* it broke, not just *that* it broke. |
| **Policy / approval** | The rule that decides if AutoOps may act alone (Autonomous) or must ask you first (Approval). |
| **Postmortem** | A short written report of what happened and how it was fixed. Stored and reused. |
| **LLM** | The AI model: OpenAI, Anthropic (Claude), Google Gemini, or a local one; each job can use a different one ([LLM_PROVIDERS.md](LLM_PROVIDERS.md)). Optional: without it AutoOps uses built-in rules. |
| **Pull request (PR)** | A proposed code change on GitHub that a human reviews and merges. |

---

## 3. What is installed (the whole picture)

```mermaid
flowchart TB
    subgraph You["Your machine / server"]
        subgraph Existing["Your existing system (NOT modified)"]
            W[web] --- API[api] --- DB[(postgres)]
            API --- R[(redis)]
        end
        subgraph AutoOps["AutoOps = 1 container + 1 volume"]
            B["autoops<br/>dashboard + API + AI agents<br/>port 8000"]
            V[("volume autoops-data<br/>database, knowledge,<br/>password, secret key")]
            B --- V
        end
        S{{"/var/run/docker.sock<br/>(how AutoOps sees and controls Docker)"}}
        B --> S
        S -.watches.-> Existing
    end
    B -.optional.-> O[OpenAI / Claude / Gemini / local model]
    B -.optional.-> G[GitHub: pull requests]
    B -.optional.-> SL[Slack]
```

Key points:

- **One container.** `autoops` is one Python process that serves both the website and the API.
- **One volume.** Everything AutoOps remembers lives in `autoops-data`. Delete the containers and
  the data is still there; delete the volume and AutoOps forgets everything.
- **It does not edit your system.** It only *joins your project's Docker network* (so it can reach
  the health URLs) and reads logs/events through the Docker socket.
- With Docker the port is bound to `127.0.0.1`, meaning only the machine itself can open it.

---

## 4. What happens during an incident (step by step)

```mermaid
sequenceDiagram
    participant S as Your service
    participant D as Detectors
    participant A as Agents (AI)
    participant P as Policy gate
    participant H as You (dashboard)
    participant G as GitHub
    S->>D: crashes / error burst / health check fails
    D->>A: new incident
    par parallel investigation
        A->>A: logs agent
        A->>A: metrics agent
        A->>A: changes agent (new deploy?)
        A->>A: knowledge agent (past incidents)
    end
    A->>A: Root cause + confidence
    A->>P: proposed action
    alt safe + Autonomous mode
        P->>S: run fix (restart, etc.)
    else needs approval
        P->>H: "Approve?"
        H->>P: Approve
        P->>S: run fix
    else bug in your code
        P->>H: "Open a pull request?"
        H->>P: Approve
        P->>G: pull request with the fix
        G->>H: you review and merge
        H->>S: you rebuild / deploy
    end
    P->>A: verify (container healthy, health URL OK)
    A->>H: resolved + postmortem
```

### The same flow, with what you see on screen

| # | What AutoOps does | Where you see it |
|---|---|---|
| 1 | **Detect**: Docker events (crash, OOM), log error bursts, failing health URL, or an alert webhook | Incidents list ([screenshot](screenshots/02-incidents.png)) |
| 2 | **Investigate** with 4 agents at the same time: logs, metrics, recent changes, similar past incidents | Incident timeline ([screenshot](screenshots/03-incident-detail.png)) |
| 3 | **Root cause**, with a category (`code_bug`, `resource_exhaustion`, `bad_deploy`, ...) and a confidence % | RCA card |
| 4 | **Plan** one or more actions, each with a risk level | Planner card |
| 5 | **Policy check**: allowed? needs a human? | Policy card (e.g. "Waiting for a human") |
| 6 | **Act**: run the fix, or open a pull request | Actions list |
| 7 | **Verify**: is it really fixed? | Verifying step |
| 8 | **Postmortem** stored for the future | Knowledge base ([screenshot](screenshots/05-knowledge.png)) |

### How the root cause is found

With a model configured, the root-cause step is an **agent** (`autoops/triage_agent/`). It gets the
collected evidence plus a rule-based hint, and may look up more before it answers (logs, metrics,
container state, datastore usage, health check, recent commits, past incidents). Its tools are
read-only and limited to 6 lookups by default.

**Rule-based quality checks** then grade the answer (does it name a real service, is it confident
enough, is it backed by the evidence?). A diagnosis that fails gets no proposed action: the incident
goes to a human. An optional LLM judge (`AUTOOPS_EVAL_JUDGE=true`) adds a second score for
information only. Without a key, or if the model fails, built-in rules give the diagnosis.

Every model call and lookup can be traced with Langfuse, off by default
([OBSERVABILITY.md](OBSERVABILITY.md)).

### The honesty rule (important)

AutoOps never says "resolved" without evidence:

- A **restart** does not fix a code bug, so for code bugs it does not restart; it proposes a PR.
- A **pull request** is not a fix. The incident stays open.
- A **merge** is not a deploy. Only after a **new container exists** with the new code *and* the
  service is healthy does AutoOps mark it resolved. (Button **I deployed it** lets you vouch.)
- Errors *stopping* is not a fix either: while a PR is waiting for you, the incident stays open.

### The three modes (the switch at the top of the dashboard)

```mermaid
flowchart LR
    O["Observe<br/>investigates, explains,<br/>proposes. Never acts."] --> A["Approval<br/>proposes, you click<br/>Approve"] --> U["Autonomous<br/>runs safe, allowlisted<br/>actions by itself"]
```

- **Observe**: the safest way to start on a real system (use it for the first day or two). The
  agents investigate and show the plan they *would* propose; nothing is executed, no approval
  buttons, and Slack gets a "would have proposed" note. The incident is left to a human.
- **Approval**: AutoOps proposes, you click Approve.
- **Autonomous**: AutoOps runs *allowlisted, safe* actions by itself. Opening a pull / merge
  request **always** needs a human, in every mode.

The mode can be set globally and **per project** (Projects → mode override), so one risky
project can stay in Observe while another is Autonomous.

---

## 5. How a code bug becomes a pull request (GitHub or GitLab)

```mermaid
flowchart LR
    E[Error burst in logs<br/>ZeroDivisionError at /carts] --> R[Root cause: code_bug<br/>file + line found in traceback]
    R --> M[Code model reads the file<br/>and writes a small fix]
    M --> Q[Plan: open_pull_request<br/>risk: medium, needs human]
    Q --> Y{You approve?}
    Y -->|yes| PR[Branch autoops/fix-... + PR on GitHub]
    PR --> MG[You merge on GitHub]
    MG --> DP["You rebuild the service<br/>(merge alone changes nothing running)"]
    DP --> OK[New container + healthy = resolved]
```

Needs: a **repository** set on the project (Projects → Repository: URL, branch `main`, and a
token that can write to it) and an LLM key (OpenAI, Claude or Gemini) or a local model for the code model.

**GitHub and GitLab are both supported** (gitlab.com and self-hosted GitLab; on GitLab it is a
*merge request*). You add the tokens in the dashboard (Settings → Integrations, or per project) and
pick the provider per project (it is detected from the URL). Details, token scopes and
troubleshooting: [GIT_HOSTS.md](GIT_HOSTS.md).

After the merge (which AutoOps detects by itself), a human can roll the fix out with one click and
watch it live: [DEPLOY.md](DEPLOY.md).

If a second incident hits the *same bug* while a fix request is open, AutoOps does not open a
duplicate: it links the existing one.

---

## 6. The `make` commands, explained

`make` is a tiny tool that runs saved shell commands. The list lives in a file called `Makefile`.
`make something` just runs the commands written under `something:`. **You only need `make` when
working from a checkout (a cloned copy of this repository).** A normal customer install uses
`install.sh` and needs no `make`.

Run these in the folder you cloned (`autoops`).

| Command | What it does | When you use it |
|---|---|---|
| `make install-lite` | Builds the AutoOps image from this code and starts it. | First time, or after you pull new code. |
| `make lite-demo` | Same, **plus** loads the demo shop's project profile and the chaos scenarios (fills the Chaos Lab). | Your normal "update and run" command while developing. |
| `make lite-password` | Prints the admin password. | You forgot the login. |
| `make lite-logs` | Shows AutoOps' live log. | Something looks wrong. |
| `make lite-down` | Stops AutoOps (data kept). | You are done for the day. |
| `make demo-up` | Starts the bundled demo shop (web, api, postgres, redis, qdrant). | You need something to break. |
| `make demo-down` | Stops the demo shop. | |
| `make chaos-list` | Lists failure scenarios. | |
| `make chaos SCENARIO=redis-oom` | Breaks the demo shop on purpose (from the terminal; the Chaos Lab page does the same with a button). | Testing. |
| `make recover SCENARIO=redis-oom` | Undoes that failure. | |
| `sh scripts/set-owner.sh OWNER [REPO]` | Re-points all install URLs / image names to a new GitHub account (see [MOVING_THE_REPO.md](MOVING_THE_REPO.md)). | Moving the repo. |
| `make rearm-bugs` | Puts the 6 seeded code bugs back in the demo shop (commits to `main`, rebuilds the demo API). | After you merged a fix PR and want to test again. |
| `make status` | Containers, health, firing alerts. | Quick check. |
| `make test` / `make lint` | Runs the automated tests / style check. | Developers. |
| `make reset` | **Deletes all data volumes.** | Only to start from zero. |

Things you will also type directly:

| Command | Meaning |
|---|---|
| `git pull origin main` | Download the newest code from GitHub. |
| `docker ps` | List running containers. |
| `docker logs -f <name>` | Follow a container's log. |
| `docker compose -f demo-target/docker-compose.yml up -d --build api` | Rebuild and restart **only the demo shop's api** from the current code. This is the "deploy" step after you merge a fix PR. |

> **Why "rebuild"?** The code is copied *into* the image when it is built. `git pull` changes your
> files, not the running container. Rebuild = repackage + restart.

---

## 7. Your first full run, in order (with what each step does)

```mermaid
flowchart TD
    A["1 git pull origin main<br/>get the latest code"] --> B["2 make lite-demo<br/>build + start AutoOps (+ demo profile)"]
    B --> C["3 open http://localhost:8000<br/>log in with the printed password"]
    C --> D["4 Settings: add an LLM key<br/>(OpenAI, Claude or Gemini)<br/>press Test connection"]
    D --> E["5 make demo-up<br/>start the demo shop"]
    E --> F["6 Projects → Add project<br/>pick the running shop, link the repo (optional)"]
    F --> G["7 Chaos Lab → run a scenario<br/>(or docker kill a container)"]
    G --> H["8 Incidents: watch it work, approve"]
    H --> I["9 merge the PR, rebuild the api, see 'resolved'"]
```

1. **`git pull origin main`**: fetches the newest code.
2. **`make lite-demo`**: builds the image (slower the first time) and starts it.
3. **Open the dashboard**, log in. The password is printed by `make lite-password`.
4. **Settings → LLM**: paste a key (OpenAI, Anthropic Claude or Google Gemini) into its card and press **Test connection**. A wrong key shows as
   `401 Incorrect API key`. Without a key AutoOps still works, rule-based.
5. **`make demo-up`**: starts the demo shop so there is something to watch.
6. **Add project**: the wizard (6 steps) lists your running Compose projects; pick one. AutoOps
   joins its network itself. The repository step is optional (needed only for pull requests).
7. **Chaos Lab**: pick e.g. `redis-oom` (safe infrastructure failure) or a `code-bug-*` scenario
   (needs the repository).
8. **Incidents**: open the new incident, watch the agents, approve what it proposes.
9. **After merging a PR**: AutoOps notices the merge by itself. On the incident, press
   **Deploy this fix**, confirm, and watch the full-screen **deployment console** (it builds the
   merged commit, replaces the container, checks health and rolls back if needed). The incident turns
   resolved once the new container is healthy and the alert is quiet. See [DEPLOY.md](DEPLOY.md).
   (By hand: `git pull origin main`, then
   `docker compose -f demo-target/docker-compose.yml up -d --build api`.)

Tip: run **one scenario at a time**; overlapping failures make incidents confusing.

---

## 8. Where the data lives and what can leave

```mermaid
flowchart LR
    subgraph Inside["Stays in your network"]
        DBX[(autoops.db: incidents, settings, audit)]
        Q[(qdrant/: postmortem search)]
        K[secret.key + admin-password]
    end
    subgraph Maybe["Leaves only if YOU configure it"]
        L[LLM endpoint<br/>secrets and emails are redacted first]
        GH[GitHub: PR with the code fix]
        SK[Slack message]
    end
    Inside -.-> Maybe
```

`LLM_MODE`: `off` (nothing leaves, rule-based), `local` (your own model server), `openai`,
or `auto`. The **Data & privacy** page lists every outbound call.

---

## 9. Map of the code (for the curious)

| Folder | What |
|---|---|
| `autoops/` | The brain: `watchers/` (detectors), `agents/` (investigators, planner, code fix, postmortem), `graph/` (the step-by-step flow), `remediation/` (safe actions + policy), `tools/` (Docker, GitHub, Prometheus), `triage_agent/` (diagnosis agent and evals), `observability/` (tracing), `api/` (HTTP endpoints) |
| `dashboard/` | The website (Next.js, exported to static files) |
| `deploy/` | The customer install files (compose, `.env.example`) |
| `install.sh upgrade.sh uninstall.sh` | One-command install / upgrade / removal |
| `demo-target/` | The demo shop, including 6 seeded bugs |
| `chaos/` | The failure scenarios |
| `docs/` | These documents |

More: [GIT_HOSTS.md](GIT_HOSTS.md) · [DEPLOY.md](DEPLOY.md) · [MOVING_THE_REPO.md](MOVING_THE_REPO.md) · [INSTALL.md](INSTALL.md) · [API.md](API.md)

---

## 10. Common questions

**"The incident says resolved but I never approved anything."** For infrastructure incidents the
alert can clear by itself (e.g. you restarted the container). For code bugs this no longer
happens while a PR is waiting.

**"No fix pull request".** The Policy/Planner card says why in plain words: no repository set,
token cannot see the repo (GitHub answers 404 for private repos), wrong branch, or the model call
failed (e.g. wrong API key).

**"Chaos Lab is empty."** Run `make lite-demo`, not `make install-lite`.

**"Is anything running on my laptop that I did not start?"** Only the AutoOps container (and
the demo shop if you started it). `make lite-down` stops AutoOps; `uninstall.sh` removes it.
