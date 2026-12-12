#!/usr/bin/env bash
# Attach every running container of a Docker Compose project to the `autoops-net` network, so
# AutoOps can reach its health endpoints and Prometheus can scrape it. No edits to the other
# project's compose file are needed, and nothing is restarted.
#
#   scripts/connect-project.sh <compose-project-name>
#
# The attachment lasts until the containers are recreated (`docker compose up --force-recreate`).
# To make it permanent, add this to the project's docker-compose.yml:
#   services:  <each service>:  networks: [default, autoops-net]
#   networks:  autoops-net: { external: true }
set -euo pipefail

project="${1:-}"
if [ -z "$project" ]; then
  echo "usage: $0 <compose-project-name>   (see: docker compose ls)" >&2
  exit 2
fi

docker network inspect autoops-net >/dev/null 2>&1 || docker network create autoops-net >/dev/null

ids=$(docker ps -q --filter "label=com.docker.compose.project=${project}")
if [ -z "$ids" ]; then
  echo "no running containers found for compose project '${project}'" >&2
  exit 1
fi

for id in $ids; do
  name=$(docker inspect -f '{{.Name}}' "$id" | sed 's#^/##')
  if docker inspect -f '{{json .NetworkSettings.Networks}}' "$id" | grep -q '"autoops-net"'; then
    echo "already connected: $name"
  else
    docker network connect autoops-net "$id"
    echo "connected:         $name"
  fi
done
