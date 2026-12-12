.PHONY: rearm-bugs install test lint network up down demo-up demo-down all-up all-down logs fire-test-alert \
        dashboard reset status chaos recover chaos-list install-lite lite-demo lite-password lite-down lite-logs

INFRA   := docker compose -f infra/docker-compose.yml
LITE    := docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.build.yml
DEMO    := docker compose -f demo-target/docker-compose.yml

# cAdvisor reads containers via containerd; pick the socket this host actually has.
CADVISOR_CONTAINERD_SOCKET ?= $(shell \
  if [ -S /run/containerd/containerd.sock ]; then echo /run/containerd/containerd.sock; \
  elif [ -S /var/run/docker/containerd/containerd.sock ]; then echo /var/run/docker/containerd/containerd.sock; \
  else echo /run/containerd/containerd.sock; fi)
export CADVISOR_CONTAINERD_SOCKET

install:
	uv sync

test:
	uv run pytest -q

lint:
	uv run ruff check autoops tests
	uv run ruff format --check autoops tests

install-lite:        ## the product install, built from this checkout: one container, SQLite, port on 127.0.0.1
	@test -f deploy/.env || { cp deploy/.env.example deploy/.env; echo "created deploy/.env (gitignored)"; }
	$(LITE) up -d --build --remove-orphans
	@echo "Dashboard: http://localhost:8000   first-run password: make lite-password"

lite-demo:           ## like install-lite, plus the demo shop's project profile and the chaos scenarios (fills Chaos Lab)
	@test -f deploy/.env || { cp deploy/.env.example deploy/.env; echo "created deploy/.env (gitignored)"; }
	$(LITE) -f deploy/docker-compose.demo.yml up -d --build
	@echo "Dashboard: http://localhost:8000   password: make lite-password   then Chaos Lab"

lite-password:       ## print the first-run admin password of the lite install
	@$(LITE) exec -T autoops cat /data/admin-password; echo

lite-logs:
	$(LITE) logs -f autoops

lite-down:           ## stop the lite install (data volume kept)
	$(LITE) down

network:
	@docker network inspect autoops-net >/dev/null 2>&1 || docker network create autoops-net

up: network          ## AutoOps platform stack
	$(INFRA) up -d --build

down:
	$(INFRA) down

dashboard: network   ## rebuild + restart AutoOps with a fresh dashboard (http://localhost:8000)
	$(INFRA) up -d --build autoops

demo-up: network     ## bundled demo-target project
	$(DEMO) up -d --build

demo-down:
	$(DEMO) down

all-up: up demo-up
all-down: demo-down down

reset:               ## stop everything and DELETE all volumes (incidents, postmortems, shop data)
	$(DEMO) down -v --remove-orphans
	$(INFRA) down -v --remove-orphans

status:              ## containers, health, scrape targets and firing alerts
	@docker ps -a --filter name=autoops- --filter name=demo-target- \
	  --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
	@echo
	@echo "Prometheus targets:"
	@curl -sf localhost:9090/api/v1/targets | python3 -c 'import sys,json; [print("  %-22s %s %s" % (t["labels"]["job"], t["health"], t["lastError"])) for t in json.load(sys.stdin)["data"]["activeTargets"]]' \
	  || echo "  (prometheus not reachable)"
	@echo "Alerts:"
	@curl -sf localhost:9090/api/v1/alerts | python3 -c 'import sys,json; a=json.load(sys.stdin)["data"]["alerts"]; [print("  %-24s %-8s %s/%s" % (x["labels"]["alertname"], x["state"], x["labels"].get("project","-"), x["labels"].get("service","-"))) for x in a] or print("  none")' \
	  || echo "  (prometheus not reachable)"

logs:
	$(INFRA) logs -f autoops

fire-test-alert:     ## send a fake alert to the generic webhook
	curl -s -X POST localhost:8000/webhooks/generic -H 'content-type: application/json' \
	  -d '{"name":"ManualTest","severity":"warning","project":"demo-target","service":"api","summary":"manual test alert"}'
	@echo

# --- chaos lab (standalone runner: docker CLI + curl, no AutoOps backend needed) ---
chaos-list:          ## list chaos scenarios
	@python3 chaos/run.py list

chaos:               ## inject a failure: make chaos SCENARIO=redis-oom
	@test -n "$(SCENARIO)" || { echo "usage: make chaos SCENARIO=<name>  (see make chaos-list)"; exit 2; }
	python3 chaos/run.py inject $(SCENARIO)

recover:             ## undo a failure: make recover SCENARIO=redis-oom
	@test -n "$(SCENARIO)" || { echo "usage: make recover SCENARIO=<name>"; exit 2; }
	python3 chaos/run.py recover $(SCENARIO)

rearm-bugs:          ## put every seeded demo code bug back (commits to main, rebuilds the demo api)
	scripts/rearm-bugs.sh
