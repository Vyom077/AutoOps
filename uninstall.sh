#!/bin/sh
# Remove AutoOps. Stops and removes ONLY the AutoOps containers (compose project "autoops");
# your own projects' containers and networks are never touched.
#   sh uninstall.sh [--dir DIR] [--purge [--yes]] [--remove-network]
# Without --purge the data volume (incidents, settings, postmortems) is kept, so a later
# install.sh picks up where you left off.
set -eu

DIR="${AUTOOPS_DIR:-${HOME:-.}/autoops}"
PURGE=0
YES=0
RM_NET=0

say() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }
die() { err "$*"; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || die "--dir needs a value"; DIR="$2"; shift 2 ;;
    --purge) PURGE=1; shift ;;
    --yes) YES=1; shift ;;
    --remove-network) RM_NET=1; shift ;;
    -h | --help)
      echo "Usage: uninstall.sh [--dir DIR] [--purge [--yes]] [--remove-network]"
      echo "  --purge           ALSO delete the data volume (all incidents and settings). Asks you to type 'delete'."
      echo "  --yes             skip that question (automation)"
      echo "  --remove-network  also remove the shared 'autoops-net' network if nothing uses it"
      echo "                    (default: left alone, other projects may be attached to it)"
      exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

command -v docker >/dev/null 2>&1 || die "Docker is not installed (or not on PATH)."
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing ('docker compose' failed)."
docker info >/dev/null 2>&1 || die "Cannot talk to the Docker daemon (is it running? do you need sudo?)."
[ -f "$DIR/docker-compose.yml" ] || die "no AutoOps install found in $DIR (use --dir)."

if [ "$PURGE" -eq 1 ] && [ "$YES" -eq 0 ]; then
  say "This permanently deletes the AutoOps data volume: incidents, postmortems, settings,"
  say "the admin password and the signing key. Your own projects are not affected."
  printf "Type 'delete' to continue: "
  answer=""
  read -r answer || true
  [ "$answer" = "delete" ] || die "not confirmed; nothing was removed."
fi

cd "$DIR"
if [ "$PURGE" -eq 1 ]; then
  docker compose down --volumes --remove-orphans
  say "AutoOps stopped and its data volume deleted."
else
  docker compose down --remove-orphans
  say "AutoOps stopped and removed. Your data volume 'autoops-data' was kept."
  say "Delete it too with:  sh uninstall.sh --purge"
fi

if [ "$RM_NET" -eq 1 ]; then
  if docker network inspect autoops-net >/dev/null 2>&1; then
    if docker network rm autoops-net >/dev/null 2>&1; then
      say "Removed network autoops-net."
    else
      say "Network autoops-net is still in use by other containers; left in place."
    fi
  fi
else
  say "The shared network 'autoops-net' (if you created it) was left alone."
fi
say "Your configuration is still in $DIR (it holds secrets). Remove it with: rm -rf $DIR"
