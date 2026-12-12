# Deploy a merged fix from the dashboard

A merged pull request changes the **repository**, not the **running service**. Until a new container
with the fix is running, the bug is still live. This page explains the **Deploy this fix** button: one
click, a full-screen console where you watch it happen, automatic rollback, and an incident that is
resolved only on evidence.

```mermaid
flowchart LR
    PR["Fix PR / MR<br/>opened by AutoOps"] --> M["You merge it<br/>(AutoOps notices by itself)"]
    M --> B["Deploy this fix<br/>(button + confirm)"]
    B --> C["Deployment console<br/>live log + steps"]
    C --> H{Healthy?}
    H -->|yes| V["Verify the incident<br/>resolved only if the alert is quiet"]
    H -->|no, auto-rollback on| R["Previous version restored"]
```

## What you see

1. On the incident, the **fix request** card says *"AutoOps checks this automatically"* while it is open.
   You never have to press anything to learn about the merge.
2. After the merge: *"Merged by … · commit abc12345"* and a primary **Deploy this fix** button.
   If it cannot be used, the button is disabled and says why: **Observe mode**, or **no deploy method**
   for that service (with a link straight to its settings).
3. A confirm dialog states exactly what will happen: which commit of which repository, which container is
   replaced (and that there is a short interruption), the health timeout, and whether automatic rollback
   is on. **The click is the approval.**
4. The **deployment console** opens full screen (no sidebar): a step rail (*Check, Fetch source, Build,
   Replace container, Health check, Verify*), a dark terminal with the live log (follow / wrap / copy), the
   commit, duration and status. Reload the page and the stored log is still there.
5. When it ends you get a banner: **succeeded** (and whether the incident was resolved), **failed**, **rolled
   back**, or **cancelled**, with *Roll back*, *Retry* and *Back to incident*.

Everything is also listed under **Deployments** in the sidebar.

## Setting it up (per service)

*Projects → your project → **Deploy*** (or the link on the disabled button). Pick one method per service:

| Method | What AutoOps does | You need |
|---|---|---|
| **Build from the repository** | downloads the merged commit from GitHub / GitLab, builds the folder you name on your Docker host, replaces the container | the project's repository + token ([GIT_HOSTS.md](GIT_HOSTS.md)); the **build context** (folder, default the root) and **Dockerfile** |
| **Pull an image your CI publishes** | pulls the tag, replaces the container | the image tag your CI pushes on merge, reachable from the Docker host (registry login on the host if private) |
| **Call my deploy webhook** | POSTs `{project, service, container, repository, commit, incident_id, deployment_id}` with `Authorization: Bearer <token>`, then waits for a new container | a URL (GitHub Actions dispatch relay, Portainer, Coolify, a script ...) and an optional token (write-only) |
| **Not set** | nothing; you deploy yourself and press **I deployed it** | nothing |

Common settings: **health timeout** (default 90 s) and **roll back automatically** (default on).
The bundled demo shop is preconfigured (`projects/demo-target.yaml`: build `demo-target/api`).

### How "build" works without touching your host

AutoOps never reads your files. It fetches the merged commit as an archive from the Git host, keeps only the
build-context folder (no symlinks, no `..` paths), and **sends it to the Docker daemon as the build context**
(AutoOps already talks to the daemon through the Docker socket). That is why nothing needs to be mounted.
The new image is tagged like the image the container runs now (or the tag you set), so a Compose file that
refers to that tag keeps working.

## What happens, step by step

| Step | Build | Pull | Webhook |
|---|---|---|---|
| Check | PR really merged (asked of the Git host, not trusted from a label), settings present, not Observe | same | same |
| Fetch source | download + repack the context | n/a | n/a |
| Build | `docker build` (streamed) | `docker pull` | `POST` the hook |
| Replace | recreate the container from the new image | same | wait for a **new container** (created after the click, or a different image) |
| Health check | container running + not docker-unhealthy + the service's health URL answers, up to the timeout | same | same |
| Verify | the incident is resolved **only if** its alert is quiet (same evidence as a manual deploy) | same | same |

Only the *Replace* step touches the running service. **Everything before it can fail or be cancelled
without any effect**: a failed build, a missing Dockerfile, a bad token, an unreachable registry all leave the
running container exactly as it was (and the error says so).

## Safety rules

- **Human click only.** No deployment starts on its own; Observe mode refuses it; in every other mode the
  confirm dialog is the approval. It is audited (`deploy_start`, `deploy_succeeded` / `deploy_failed` ...).
- **One at a time per service.** A second click gets `409` while one runs.
- **Automatic rollback.** If the new version is not healthy within the timeout, AutoOps recreates the previous
  image and says plainly whether the old version is healthy again. With rollback off, the failed version stays
  up and you can roll back from the console.
- **Cancel** works until the container is replaced; after that, use rollback.
- **No false claims.** The incident resolves only when the service is healthy *and* its alert is quiet. A
  healthy service whose alert is still firing leaves the incident open with the reason; AutoOps keeps checking.
- **Logs are redacted** (keys, tokens, URL credentials, emails) before they are stored or streamed, and capped
  at 2 MB. The webhook's query string and token are never logged.
- **No false incidents.** The container AutoOps replaces is marked as an expected disruption so its `die`
  events do not open a new incident.
- A deployment interrupted by an AutoOps restart is marked **failed** with a note to check the service.

## Troubleshooting

| You see | Meaning and fix |
|---|---|
| Button disabled, "Observe mode never acts" | switch the project (or global) mode to Approval / Autonomous |
| Button disabled, "No deploy method is configured" | Projects → project → Deploy |
| "Could not download the source: … cannot find that commit" | the token cannot see the repository, or the merge commit is not on the host yet |
| "`Dockerfile` was not found in the build context `x`" | fix **Build context** / **Dockerfile** to match the repository layout |
| "The build failed: … non-zero code" | the Dockerfile's own error; the log shows the failing step; the service is untouched |
| "The new version is not healthy … Rolled back" | the log's health lines say what the health URL / container reported; fix the code and merge again |
| "no new container appeared" (webhook) | your pipeline accepted the call but did not replace the container within the health timeout |
| Healthy, but "the incident is not resolved yet" | the alert is still firing (e.g. the error rate window has not cleared); AutoOps keeps checking and resolves it |

## What is verified

On a real Docker daemon (busybox images, the real `DockerTool` and the real runner, with GitHub and the health
URL faked): build from a repacked archive and replace the container (the **new image's CMD runs**), a broken
Dockerfile leaving the running container untouched, a manual rollback, and an unhealthy new version rolled back
automatically. Everything else (cancel, concurrent clicks, webhook and pull methods, observe mode, log
redaction and capping, restart recovery) is covered by `tests/test_deploy.py` against fakes.

**Not yet run for real:** a deployment of a Compose service with ports, volumes and several networks (the
container config is copied as-is, as for the existing `rollback_image` action), a private registry for
the pull method, a real CI webhook, GitLab archives with a token.

> Found while verifying: recreating a container copied its old CMD / ENTRYPOINT / ENV, so a rebuilt image that
> changed its CMD still ran the old one. `DockerTool.recreate` now keeps only what the user set and lets the
> new image's defaults apply (this also fixes `rollback_image`).
