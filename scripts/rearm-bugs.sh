#!/usr/bin/env bash
# Put every seeded demo code bug back, so the code-fix demo can be run again.
#
# AutoOps reads the code from GitHub and opens its fix PRs against `main`, and after a PR is merged
# the bug is gone. This restores the pristine, bug-armed demo app (demo-target/bugs/app.armed.py),
# commits it to main and rebuilds the demo api container so the running service has the bugs again.
#
#   scripts/rearm-bugs.sh            # needs: on branch main, clean demo-target/api/app.py
#
# Then run any chaos scenario named code-bug* (Chaos Lab, or `make chaos SCENARIO=code-bug-search`).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

BRANCH="${REARM_BRANCH:-main}"          # the branch AutoOps patches (Projects -> Repository)
SRC=demo-target/bugs/app.armed.py
DST=demo-target/api/app.py

current=$(git branch --show-current)
if [ "$current" != "$BRANCH" ]; then
  echo "You are on '$current'. Switch first:  git checkout $BRANCH && git pull" >&2
  exit 1
fi
if ! git diff --quiet -- "$DST" || ! git diff --cached --quiet -- "$DST"; then
  echo "$DST has uncommitted changes; commit or discard them first." >&2
  exit 1
fi

git pull --no-rebase --quiet origin "$BRANCH"

if cmp -s "$SRC" "$DST"; then
  echo "All seeded bugs are already armed on $BRANCH."
else
  cp "$SRC" "$DST"
  git add "$DST"
  git commit -q -m "demo: re-arm the seeded code bugs"
  git push -q origin "HEAD:$BRANCH"
  echo "Re-armed the bugs and pushed to $BRANCH."
fi

echo "Rebuilding the demo api so the running service has the bugs again..."
docker compose -f demo-target/docker-compose.yml up -d --build api
echo "Done. Run a code-bug* scenario in Chaos Lab."
