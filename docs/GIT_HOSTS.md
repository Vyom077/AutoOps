# Git hosts: GitHub and GitLab

For a bug in your own code, AutoOps reads the failing file from your repository, has the model
write a small fix, and opens a **pull request (GitHub)** or **merge request (GitLab)**. A human
reviews and merges; AutoOps never merges. Both hosts work the same way and **both can be used at
the same time**, one per project.

```mermaid
flowchart LR
    P[Project repository URL] --> D{Which host?}
    D -->|github.com, or provider = GitHub| GH[GitHub API<br/>fine-grained token]
    D -->|host contains 'gitlab', or provider = GitLab| GL[GitLab API v4<br/>access token]
    GH --> PR[pull request]
    GL --> MR[merge request]
```

## Where you set it (all in the dashboard)

| What | Where |
|---|---|
| A **global token** per host (used by every project on that host) | Settings → Integrations → GitHub token / GitLab token |
| The project's repository, branch, **provider** and an optional **project-only token** | Projects → (your project) → Repository, and step 5 of the *Add project* wizard |

A project's own token wins; otherwise the global token **for that repository's host** is used.
A GitLab repository never borrows the GitHub token (or the other way around). The page shows
whether a token comes from the dashboard or from `.env` (a dashboard value overrides `.env`).
Tokens are write-only: they are never shown again.

The same values can be set with environment variables: `AUTOOPS_GITHUB_TOKEN`,
`AUTOOPS_GITLAB_TOKEN`, and (rarely) `AUTOOPS_GITLAB_API_URL` / `AUTOOPS_GITHUB_API_URL`.

## Which host is it? (the *Provider* setting)

| Repository URL | Provider `auto` decides |
|---|---|
| `https://github.com/acme/shop` | GitHub |
| `https://gitlab.com/acme/platform/shop` (nested groups are fine) | GitLab |
| `https://gitlab.corp.example/acme/shop` | GitLab (the name contains "gitlab") |
| `https://git.corp.example/acme/shop` | **cannot tell**: choose *GitHub* or *GitLab* in the project |
| `git@gitlab.com:acme/shop.git`, `ssh://git@host/...` | the same rules; the URL form does not matter |

Self-hosted GitLab: AutoOps calls `https://<host of the repository URL>/api/v4`. GitHub Enterprise
Server: set Provider to GitHub; it calls `https://<host>/api/v3`. AutoOps must be able to reach
that host from its container (same network, DNS, and a CA it trusts for internal TLS).

## Creating the token

**GitHub**: a *fine-grained personal access token*. *Resource owner* = the **organization** that
owns the repository (not your user), *Repository access* = only that repository, permissions
**Contents: read/write** and **Pull requests: read/write**. An organization owner may have to
approve it.

**GitLab**: Settings → Access tokens on the **project** (or group, or your user). Scopes: **`api`**
(it needs to create a branch, a commit and a merge request). Role: **Developer** or higher.
Set an expiry you will remember: an expired token looks like "cannot see the repository".

## What AutoOps does with it

1. Reads the repository metadata, the branch, the file list and the file named in the stack trace.
2. After **you approve** the plan: creates a branch `autoops/fix-<service>-<time>`, commits the
   change (GitHub: one commit per file; GitLab: one commit for all files), and opens the request.
   If a merge request for that branch is already open (GitLab), it is reused.
3. Polls the request. When it is merged **and** the service has been redeployed (a new container
   exists) and is healthy, the incident resolves. A merge alone is not a deploy.

Only AutoOps' own branch and request are written; nothing else in the repository is touched.
Opening a request **always needs a human**, in every mode.

## Merge detection is automatic

You never have to press a button to tell AutoOps a fix was merged.

```mermaid
flowchart LR
    PR["Fix PR / MR is open"] --> P["AutoOps checks it every 20 s"]
    PR -. optional .-> W["Repository webhook<br/>POST /webhooks/git"]
    P --> M{Merged?}
    W --> M
    M -->|yes| N["Incident shows 'merged'<br/>Slack note, commit recorded"]
    N --> D["Deploy this fix (dashboard)<br/>or deploy it yourself"]
    D --> R["New container healthy<br/>= resolved"]
```

- **Polling (always on):** every `AUTOOPS_PR_WATCH_INTERVAL_SECONDS` (default 20 s) each open fix
  request is looked up; this needs only the token you already gave AutoOps.
- **Webhook (optional, instant):** set `AUTOOPS_GIT_WEBHOOK_SECRET` in `.env`, then add a webhook
  on the repository pointing at `http://<autoops-host>:8000/webhooks/git` (it must be reachable by
  GitHub / GitLab; for a private network use polling or a tunnel/reverse proxy):
  - **GitHub:** Settings → Webhooks → Add webhook; content type `application/json`; Secret = the
    value; event **Pull requests**.
  - **GitLab:** Settings → Webhooks; Secret token = the value; trigger **Merge request events**.
- On the first sight of a merge AutoOps stores the merge commit (`pr_merge_sha`) and time, adds a
  timeline step, and sends one Slack message. The incident is **not** resolved by the merge: it
  resolves when the fix is deployed and the service is healthy.
- A request closed without a merge is noticed too; the incident stays open for a human.

## One bug, one request

If another incident already has an open fix request for the *same bug* (same service, same
exception type, same file), AutoOps does not open a second one. The new incident says so and links
the existing request.

## Troubleshooting

Every failure says why on the incident (Planner / Escalation step) and in the project's readiness
checklist.

| You see | Meaning and fix |
|---|---|
| "no GitLab token is configured" | add a GitLab token (Settings, or the project's repository token) |
| "GitLab cannot see … with this token" | a private project answers **404**, not 403, when the token has no access: check the token's project/group, scope `api`, role, expiry |
| "branch `main` does not exist" | the project's branch is wrong; the message names the real default branch |
| "cannot tell whether git.corp.example is GitHub or GitLab" | set *Provider* on the project |
| "GitLab refused the request: … 403" | role below Developer, or the branch is protected against pushes by this token |

Check a GitLab token by hand:

```sh
curl -s -H "PRIVATE-TOKEN: $TOKEN" "https://gitlab.com/api/v4/projects/acme%2Fshop" | head -c 300
curl -s -H "PRIVATE-TOKEN: $TOKEN" "https://gitlab.com/api/v4/projects/acme%2Fshop/repository/branches/main" | head -c 200
```

## What leaves your network

The host's API only (github.com / your GitLab), carrying the request title, description, and the
**full content of the changed files**. The *Data & privacy* page lists GitHub and GitLab separately.

## Other hosts (Bitbucket, Gitea, Azure DevOps)

Not built. The `GitClient` protocol in `autoops/tools/git.py` is ~8 methods; see
[CONTRIBUTING.md](../CONTRIBUTING.md#adding-a-git-host).
