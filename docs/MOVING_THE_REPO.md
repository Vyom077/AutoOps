# Moving this repository to a new account

You can publish this project under any account or organization. Nothing depends on the current
owner except text references, and a script rewrites them.

```sh
git clone <this repo> autoops && cd autoops
sh scripts/set-owner.sh NEW_OWNER [NEW_REPO] --dry-run     # list the files that would change
sh scripts/set-owner.sh NEW_OWNER [NEW_REPO]               # rewrite them
git diff --stat                                            # review
```

What it rewrites: the one-line install URL, `upgrade.sh`/`install.sh` download URL, the image names
`ghcr.io/<owner>/<repo>` (lower-cased, as GHCR requires) in `deploy/docker-compose.yml`,
`.env.example`, the Dockerfile labels, the docs, and the demo project's repository URL. The CI and
release workflows use `${{ github.repository }}`, so they follow the new home automatically.
`tests/test_set_owner.py` proves the script leaves no old reference behind.

## Checklist

1. Create an empty repository in the new account. (Not a fork: the history below is clean.)
2. Run the script, review, commit, `git remote set-url origin <new url>`, `git push -u origin main`.
3. History was scanned for secrets before this was written: only fake test fixtures (redaction
   tests) appear. Re-run your own scanner (e.g. gitleaks) if your policy requires it.
4. Settings → Actions → allow workflows; Settings → Packages: images are created on the first tag.
5. **Private or public, your choice.** Private: install from a checkout (`make lite-demo`) or let
   users `docker login ghcr.io` (see [INSTALL.md](INSTALL.md#private-repository--private-packages)).
   Public later: make the repository and the package public, then tag `v2.0.0`.
6. Review the placeholders you may want to change: `LICENSE` (Apache-2.0 today), the contact in
   `SECURITY.md`, and the example project names in `docs/` (replace them with your own before a
   public launch).
7. Tag `v2.0.0` to run the release workflow (builds a multi-arch image; it has never run yet).

## Hosting on GitLab instead

AutoOps works against **any** repository host for *its customers' code*. This project itself is
developed with GitHub Actions. To host this repo on GitLab you would port `.github/workflows/*` to
`.gitlab-ci.yml` (build the image, run `uv run pytest`) and point `AUTOOPS_IMAGE_REPO` at the
GitLab Container Registry; the install scripts download from a raw-file URL set by
`AUTOOPS_RAW_URL`.
