#!/bin/sh
# Re-point every GitHub owner/repository reference in this checkout to a new home.
#
#   scripts/set-owner.sh NEW_OWNER [NEW_REPO] [--dry-run]
#
# Rewrites install URLs, image names (ghcr.io/<owner>/<repo>, lower-cased as GHCR requires),
# docs and demo data. It changes files only; it never touches git, remotes or the network.
set -eu

OLD_OWNER="datascience-spec"
OLD_REPO="autoops-vyom"

DRY=0
NEW_OWNER=""
NEW_REPO=""
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)
      if [ -z "$NEW_OWNER" ]; then NEW_OWNER="$a"
      elif [ -z "$NEW_REPO" ]; then NEW_REPO="$a"
      else echo "too many arguments" >&2; exit 2; fi ;;
  esac
done
[ -n "$NEW_OWNER" ] || { echo "usage: $0 NEW_OWNER [NEW_REPO] [--dry-run]" >&2; exit 2; }
NEW_REPO="${NEW_REPO:-$OLD_REPO}"

case "$NEW_OWNER$NEW_REPO" in
  *[!A-Za-z0-9._-]*) echo "owner and repository may only contain letters, digits, . _ -" >&2; exit 2 ;;
esac

cd "$(dirname "$0")/.."
LOWER_OWNER=$(printf '%s' "$NEW_OWNER" | tr 'A-Z' 'a-z')
LOWER_REPO=$(printf '%s' "$NEW_REPO" | tr 'A-Z' 'a-z')

files=$(grep -rIlis -e "$OLD_OWNER" . \
  --exclude-dir=.git --exclude-dir=node_modules --exclude-dir=.next --exclude-dir=.venv \
  --exclude-dir=__pycache__ --exclude=uv.lock --exclude=package-lock.json \
  --exclude=set-owner.sh || true)

[ -n "$files" ] || { echo "nothing to change"; exit 0; }
for f in $files; do
  if [ "$DRY" -eq 1 ]; then
    echo "would update $f"
    continue
  fi
  # ghcr.io image names must be lower-case; everything else keeps the case you typed
  sed -i \
    -e "s#ghcr\.io/$OLD_OWNER/$OLD_REPO#ghcr.io/$LOWER_OWNER/$LOWER_REPO#gI" \
    -e "s#$OLD_OWNER/$OLD_REPO#$NEW_OWNER/$NEW_REPO#gI" \
    -e "s#^cd $OLD_REPO\$#cd $NEW_REPO#I" \
    -e "s#$OLD_OWNER#$NEW_OWNER#g" "$f"
  echo "updated $f"
done
[ "$DRY" -eq 1 ] || echo "done: references now point to $NEW_OWNER/$NEW_REPO"
