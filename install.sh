#!/bin/sh
# AutoOps installer: one command, no clone, no build.
#   curl -fsSL https://raw.githubusercontent.com/Vyom077/autoops/main/install.sh | sh
# More:  curl -fsSL .../install.sh | sh -s -- --full --version 1.0.0      (see --help)
# Safe to re-run: keeps your .env (and so your secrets and admin password), refreshes the compose
# file, pulls images and recreates the containers. Nothing outside the install directory changes.
set -eu

RAW_URL="${AUTOOPS_RAW_URL:-https://raw.githubusercontent.com/Vyom077/autoops}"
REF="${AUTOOPS_REF:-main}"
DIR="${AUTOOPS_DIR:-${HOME:-.}/autoops}"
VERSION=""
FULL=0
START=1
BIND=""
HOST=""
LLM_KEY=""
WAIT_SECONDS="${AUTOOPS_WAIT_SECONDS:-120}"

say() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }
die() { err "$*"; exit 1; }

usage() {
  cat <<'EOF'
AutoOps installer

Usage: install.sh [options]

  --dir DIR        install directory (default: $HOME/autoops)
  --version V      image tag to run, e.g. 1.0.0 (default: latest)
  --ref REF        git ref to download the compose files from (default: main; use a tag like v1.0.0)
  --full           also run Prometheus + Alertmanager + cAdvisor (monitoring stack)
  --bind ADDR      address to publish the port on (default: 127.0.0.1 = this machine only).
                   0.0.0.0 exposes AutoOps to your network: the login is then the only protection.
  --host NAME      public host name or IP used in the printed URLs when --bind is not loopback
  --llm-key KEY    OpenAI API key (default: none; AutoOps runs rule-based, nothing leaves your network)
  --no-start       only write the files; pull and start nothing
  -h, --help       this help

Environment: AUTOOPS_RAW_URL (where files are downloaded from), AUTOOPS_DIR, AUTOOPS_WAIT_SECONDS,
GITHUB_TOKEN (to download from a private repository; images in a private registry need
`docker login ghcr.io` first).
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || die "--dir needs a value"; DIR="$2"; shift 2 ;;
    --version) [ $# -ge 2 ] || die "--version needs a value"; VERSION="${2#v}"; shift 2 ;;
    --ref) [ $# -ge 2 ] || die "--ref needs a value"; REF="$2"; shift 2 ;;
    --full) FULL=1; shift ;;
    --bind) [ $# -ge 2 ] || die "--bind needs a value"; BIND="$2"; shift 2 ;;
    --host) [ $# -ge 2 ] || die "--host needs a value"; HOST="$2"; shift 2 ;;
    --llm-key) [ $# -ge 2 ] || die "--llm-key needs a value"; LLM_KEY="$2"; shift 2 ;;
    --no-start) START=0; shift ;;
    -h | --help) usage; exit 0 ;;
    *) err "unknown option: $1"; usage >&2; exit 2 ;;
  esac
done

# --- 1. prerequisites -----------------------------------------------------------------------
command -v docker >/dev/null 2>&1 || die "Docker is not installed (or not on PATH).
  Install Docker Engine: https://docs.docker.com/engine/install/  (Docker Desktop also works)
  then run this installer again."

docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing ('docker compose' failed).
  Install the Compose plugin: https://docs.docker.com/compose/install/
  (the old 'docker-compose' v1 binary is not supported)."

docker info >/dev/null 2>&1 || die "Cannot talk to the Docker daemon.
  - Is Docker running?        sudo systemctl start docker
  - No permission?            add yourself to the docker group (sudo usermod -aG docker \$USER, then log in again)
                              or re-run this installer with sudo."

if command -v curl >/dev/null 2>&1; then
  DL=curl
elif command -v wget >/dev/null 2>&1; then
  DL=wget
else
  die "Neither curl nor wget is available; install one of them."
fi

# fetch URL DEST: download atomically; sends GITHUB_TOKEN when set (private repositories).
fetch() {
  _url="$1"
  _dest="$2"
  _tmp="$_dest.part"
  _rc=0
  if [ "$DL" = curl ]; then
    if [ -n "${GITHUB_TOKEN:-}" ]; then
      curl -fsSL -H "Authorization: token $GITHUB_TOKEN" -o "$_tmp" "$_url" || _rc=$?
    else
      curl -fsSL -o "$_tmp" "$_url" || _rc=$?
    fi
  else
    if [ -n "${GITHUB_TOKEN:-}" ]; then
      wget -q --header="Authorization: token $GITHUB_TOKEN" -O "$_tmp" "$_url" || _rc=$?
    else
      wget -q -O "$_tmp" "$_url" || _rc=$?
    fi
  fi
  if [ "$_rc" -ne 0 ]; then
    rm -f "$_tmp"
    die "could not download $_url
  Check the network and the ref (--ref). For a private repository set GITHUB_TOKEN to a token that can read it."
  fi
  mv "$_tmp" "$_dest"
}

# set_env KEY VALUE: replace or append KEY=VALUE in .env (values must be plain: no spaces or quotes).
set_env() {
  case "$2" in
    *[!A-Za-z0-9_.:/,@+=-]*) die "value for $1 contains characters this installer will not write; edit $DIR/.env by hand" ;;
  esac
  { grep -v "^$1=" "$DIR/.env" 2>/dev/null || true; printf '%s=%s\n' "$1" "$2"; } >"$DIR/.env.new"
  chmod 600 "$DIR/.env.new" 2>/dev/null || true
  mv "$DIR/.env.new" "$DIR/.env"
}

# get_env KEY: current value in .env (empty when unset).
get_env() {
  { grep "^$1=" "$DIR/.env" 2>/dev/null || true; } | tail -n 1 | cut -d= -f2-
}

gen_secret() {
  head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'
}

# --- 2. files -------------------------------------------------------------------------------
mkdir -p "$DIR/monitoring" || die "cannot create $DIR"
chmod 700 "$DIR" 2>/dev/null || true
say "Installing AutoOps into $DIR"

base="$RAW_URL/$REF"
fetch "$base/deploy/docker-compose.yml" "$DIR/docker-compose.yml"
fetch "$base/deploy/.env.example" "$DIR/.env.example"

if [ ! -f "$DIR/.env" ]; then
  cp "$DIR/.env.example" "$DIR/.env"
  chmod 600 "$DIR/.env"
  say "Created $DIR/.env"
else
  say "Keeping your existing $DIR/.env"
fi

if [ -z "$(get_env AUTOOPS_SECRET_KEY)" ]; then
  set_env AUTOOPS_SECRET_KEY "$(gen_secret)"
fi

if [ -n "$VERSION" ]; then set_env AUTOOPS_VERSION "$VERSION"; fi
if [ -n "$LLM_KEY" ]; then set_env AUTOOPS_OPENAI_API_KEY "$LLM_KEY"; fi

if [ "$FULL" -eq 1 ]; then
  fetch "$base/deploy/docker-compose.full.yml" "$DIR/docker-compose.full.yml"
  for f in prometheus.yml alerts.yml alertmanager.yml; do
    # keep monitoring configs you may have edited
    if [ ! -f "$DIR/monitoring/$f" ]; then fetch "$base/deploy/monitoring/$f" "$DIR/monitoring/$f"; fi
  done
  set_env COMPOSE_FILE "docker-compose.yml:docker-compose.full.yml"
  if [ -z "$(get_env CADVISOR_CONTAINERD_SOCKET)" ]; then
    if [ -S /run/containerd/containerd.sock ]; then
      set_env CADVISOR_CONTAINERD_SOCKET /run/containerd/containerd.sock
    elif [ -S /var/run/docker/containerd/containerd.sock ]; then
      set_env CADVISOR_CONTAINERD_SOCKET /var/run/docker/containerd/containerd.sock
    fi
  fi
else
  # a previous --full install keeps working: refresh its extra files too
  case "$(get_env COMPOSE_FILE)" in
    *docker-compose.full.yml*) fetch "$base/deploy/docker-compose.full.yml" "$DIR/docker-compose.full.yml" ;;
  esac
fi

if [ -n "$BIND" ]; then set_env AUTOOPS_BIND "$BIND"; fi
BIND_NOW="$(get_env AUTOOPS_BIND)"
BIND_NOW="${BIND_NOW:-127.0.0.1}"
API_PORT="$(get_env AUTOOPS_API_PORT)"
API_PORT="${API_PORT:-8000}"

case "$BIND_NOW" in
  127.0.0.1 | localhost | ::1) PUBLIC_HOST=localhost ;;
  *)
    PUBLIC_HOST="$HOST"
    if [ -z "$PUBLIC_HOST" ]; then
      PUBLIC_HOST="$(hostname -I 2>/dev/null | cut -d' ' -f1 || true)"
    fi
    [ -n "$PUBLIC_HOST" ] || PUBLIC_HOST="<this-host>"
    cat >&2 <<EOF

  !!  WARNING: AutoOps is bound to $BIND_NOW, so anyone who can reach this machine can open it.
  !!  AutoOps can control Docker on this host. The login is the ONLY protection:
  !!  use a strong AUTOOPS_ADMIN_PASSWORD, put a TLS reverse proxy in front (docs/INSTALL.md)
  !!  and firewall the port ($API_PORT).

EOF
    if [ "$PUBLIC_HOST" != "<this-host>" ]; then
      # notification links must open from other machines
      if [ -z "$(get_env AUTOOPS_DASHBOARD_URL)" ]; then set_env AUTOOPS_DASHBOARD_URL "http://$PUBLIC_HOST:$API_PORT"; fi
    else
      say "Could not detect this host's address: set AUTOOPS_DASHBOARD_URL in $DIR/.env (docs/INSTALL.md)."
    fi
    ;;
esac

URL="http://$PUBLIC_HOST:$API_PORT"

if [ "$START" -eq 0 ]; then
  say ""
  say "Files written to $DIR (nothing started). Start it with:"
  say "  cd $DIR && docker compose up -d"
  exit 0
fi

# --- 3. start -------------------------------------------------------------------------------
cd "$DIR"
say "Pulling images (this is the slow part, about a minute)..."
if ! docker compose pull; then
  die "could not pull the images.
  - Private registry / private package?  docker login ghcr.io   (user + a token with read:packages), then re-run.
  - Unknown tag?  check --version.   - Offline?  check the network."
fi
say "Starting AutoOps..."
docker compose up -d --remove-orphans || die "docker compose up failed (see the output above)."

say "Waiting for AutoOps to become healthy (up to ${WAIT_SECONDS}s)..."
waited=0
until docker compose exec -T autoops python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=4)" >/dev/null 2>&1; do
  if [ "$waited" -ge "$WAIT_SECONDS" ]; then
    err "the API did not become healthy in ${WAIT_SECONDS}s. Look at the log:  cd $DIR && docker compose logs --tail 80 autoops"
    exit 1
  fi
  sleep 2
  waited=$((waited + 2))
done

# --- 4. first-run admin password -------------------------------------------------------------
PASSWORD="$(get_env AUTOOPS_ADMIN_PASSWORD)"
SOURCE="the AUTOOPS_ADMIN_PASSWORD you set in $DIR/.env"
if [ -z "$PASSWORD" ]; then
  SOURCE="generated on first start; also stored in the data volume (/data/admin-password)"
  tries=0
  while [ "$tries" -lt 10 ]; do
    PASSWORD="$(docker compose exec -T autoops cat /data/admin-password 2>/dev/null | tr -d '\r\n' || true)"
    [ -n "$PASSWORD" ] && break
    tries=$((tries + 1))
    sleep 1
  done
fi

say ""
say "=============================================================="
say "  AutoOps is running"
say ""
say "  Open:      $URL"
say "  Login:     the single admin account"
if [ -n "$PASSWORD" ]; then
  say "  Password:  $PASSWORD"
  say "             ($SOURCE)"
else
  say "  Password:  not found yet. Show it with:  cd $DIR && docker compose logs autoops | grep -i password"
fi
say "=============================================================="
say ""
say "Next steps:"
say "  1. Open $URL and log in."
say "  2. Add project: pick your Compose project from the list (no changes to it needed)."
say "  3. Done. Check the readiness list, then kill a container to see AutoOps work."
say ""
say "Manage:  cd $DIR && docker compose logs -f autoops   (upgrade.sh to update, uninstall.sh to remove)"
