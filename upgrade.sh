#!/bin/sh
# Upgrade AutoOps: refresh the compose file, pull new images, recreate the containers.
# Your data (the autoops-data volume) and your .env are never touched.
#   sh upgrade.sh [--dir DIR] [--version V] [--ref REF] [--no-compose]
set -eu

RAW_URL="${AUTOOPS_RAW_URL:-https://raw.githubusercontent.com/Vyom077/autoops}"
REF="${AUTOOPS_REF:-main}"
DIR="${AUTOOPS_DIR:-${HOME:-.}/autoops}"
VERSION=""
REFRESH=1
WAIT_SECONDS="${AUTOOPS_WAIT_SECONDS:-120}"

say() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }
die() { err "$*"; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || die "--dir needs a value"; DIR="$2"; shift 2 ;;
    --version) [ $# -ge 2 ] || die "--version needs a value"; VERSION="${2#v}"; shift 2 ;;
    --ref) [ $# -ge 2 ] || die "--ref needs a value"; REF="$2"; shift 2 ;;
    --no-compose) REFRESH=0; shift ;;
    -h | --help)
      echo "Usage: upgrade.sh [--dir DIR] [--version V] [--ref REF] [--no-compose]"
      echo "  --version V     switch to image tag V (default: keep the tag in .env, usually latest)"
      echo "  --no-compose    do not re-download the compose files"
      exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

command -v docker >/dev/null 2>&1 || die "Docker is not installed (or not on PATH)."
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing ('docker compose' failed)."
docker info >/dev/null 2>&1 || die "Cannot talk to the Docker daemon (is it running? do you need sudo?)."
[ -f "$DIR/docker-compose.yml" ] || die "no AutoOps install found in $DIR (use --dir, or run install.sh first)."

get_env() {
  { grep "^$1=" "$DIR/.env" 2>/dev/null || true; } | tail -n 1 | cut -d= -f2-
}

if [ -n "$VERSION" ]; then
  case "$VERSION" in
    *[!A-Za-z0-9_.-]*) die "invalid version: $VERSION" ;;
  esac
  { grep -v '^AUTOOPS_VERSION=' "$DIR/.env" 2>/dev/null || true; printf 'AUTOOPS_VERSION=%s\n' "$VERSION"; } >"$DIR/.env.new"
  chmod 600 "$DIR/.env.new" 2>/dev/null || true
  mv "$DIR/.env.new" "$DIR/.env"
fi

if [ "$REFRESH" -eq 1 ]; then
  if command -v curl >/dev/null 2>&1; then DL=curl; elif command -v wget >/dev/null 2>&1; then DL=wget; else die "Neither curl nor wget is available."; fi
  fetch() {
    _rc=0
    if [ "$DL" = curl ]; then
      if [ -n "${GITHUB_TOKEN:-}" ]; then
        curl -fsSL -H "Authorization: token $GITHUB_TOKEN" -o "$2.part" "$1" || _rc=$?
      else
        curl -fsSL -o "$2.part" "$1" || _rc=$?
      fi
    else
      if [ -n "${GITHUB_TOKEN:-}" ]; then
        wget -q --header="Authorization: token $GITHUB_TOKEN" -O "$2.part" "$1" || _rc=$?
      else
        wget -q -O "$2.part" "$1" || _rc=$?
      fi
    fi
    if [ "$_rc" -ne 0 ]; then rm -f "$2.part"; die "could not download $1 (private repo? set GITHUB_TOKEN; or use --no-compose)"; fi
    mv "$2.part" "$2"
  }
  base="$RAW_URL/$REF"
  fetch "$base/deploy/docker-compose.yml" "$DIR/docker-compose.yml"
  fetch "$base/deploy/.env.example" "$DIR/.env.example"
  case "$(get_env COMPOSE_FILE)" in
    *docker-compose.full.yml*) fetch "$base/deploy/docker-compose.full.yml" "$DIR/docker-compose.full.yml" ;;
  esac
fi

cd "$DIR"
say "Pulling new images..."
docker compose pull || die "could not pull the images (private registry? docker login ghcr.io; wrong --version?)."
say "Recreating containers (data is kept)..."
docker compose up -d --remove-orphans || die "docker compose up failed."

waited=0
until docker compose exec -T autoops python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=4)" >/dev/null 2>&1; do
  if [ "$waited" -ge "$WAIT_SECONDS" ]; then
    err "the API did not become healthy in ${WAIT_SECONDS}s: docker compose logs --tail 80 autoops"
    exit 1
  fi
  sleep 2
  waited=$((waited + 2))
done

cid="$(docker compose ps -q autoops 2>/dev/null | head -n 1 || true)"
ver=""
if [ -n "$cid" ]; then
  ver="$(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$cid" 2>/dev/null || true)"
fi
tag="$(get_env AUTOOPS_VERSION)"
say ""
say "AutoOps is up to date and healthy. Version: ${ver:-unknown} (image tag: ${tag:-latest})"
say "Your data and .env were kept."
