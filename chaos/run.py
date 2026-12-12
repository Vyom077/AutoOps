#!/usr/bin/env python3
"""Standalone chaos runner: executes chaos/scenarios/*.yaml with the docker CLI.

No AutoOps backend needed. Same step semantics as the backend's chaos runner (docs/API.md,
"Chaos lab"):

  exec                  docker exec <container> <cmd...>   (cmd is an argv list, no shell;
                        use ["sh", "-c", "..."] for pipes). Optional: detach (docker exec -d),
                        ignore_errors.
  stop_container        docker stop <container>             (optional: timeout seconds)
  kill_container        docker kill <container>             (optional: signal, default SIGKILL)
  start_container       docker start <container>
  http_load             <rps> requests/s for <seconds> to <url>, blocking until done. Runs in a
                        throwaway container on the autoops-net network so in-network URLs such as
                        http://demo-target-api:8000 work unchanged. Optional: method, concurrency.
  sleep                 sleep <seconds>
  set_env_and_recreate  recreate the service's compose container with extra env vars
                        (docker compose up --force-recreate --no-deps --no-build).

`service` names are resolved to container names through projects/<project>.yaml (fallback:
"<project>-<service>").

Usage:
  chaos/run.py list
  chaos/run.py show <scenario>
  chaos/run.py inject <scenario> [--dry-run]
  chaos/run.py recover <scenario> [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = Path(os.getenv("AUTOOPS_CHAOS_DIR", ROOT / "chaos" / "scenarios"))
PROJECTS_DIR = Path(os.getenv("AUTOOPS_PROJECTS_DIR", ROOT / "projects"))
LOAD_SCRIPT = ROOT / "chaos" / "load.py"
LOAD_IMAGE = os.getenv("CHAOS_LOAD_IMAGE", "python:3.15.2-slim")
LOAD_NETWORK = os.getenv("CHAOS_LOAD_NETWORK", "autoops-net")
STEP_TYPES = {
    "exec", "stop_container", "kill_container", "start_container",
    "http_load", "sleep", "set_env_and_recreate",
}  # fmt: skip


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_scenarios() -> dict[str, dict]:
    out = {}
    for path in sorted(SCENARIOS_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text())
        out[data["name"]] = data
    return out


def container_for(project: str, service: str) -> str:
    profile = PROJECTS_DIR / f"{project}.yaml"
    if profile.exists():
        svc = (yaml.safe_load(profile.read_text()).get("services") or {}).get(service)
        if svc and svc.get("container"):
            return svc["container"]
    return f"{project}-{service}"


def run(cmd: list[str], dry: bool, check: bool = True) -> subprocess.CompletedProcess | None:
    log("$ " + " ".join(cmd))
    if dry:
        return None
    res = subprocess.run(cmd, capture_output=True, text=True)
    for stream in (res.stdout, res.stderr):
        for line in stream.strip().splitlines()[-15:]:
            print("    " + line)
    if check and res.returncode != 0:
        raise RuntimeError(f"command failed with exit code {res.returncode}")
    return res


def step_set_env_and_recreate(container: str, env: dict, dry: bool) -> None:
    fmt = '{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}'  # noqa: E501
    info = subprocess.run(
        ["docker", "inspect", "-f", fmt, container], capture_output=True, text=True, check=True
    ).stdout.strip()
    project, service, files, workdir = info.split("|")
    override = {"services": {service: {"environment": {k: str(v) for k, v in env.items()}}}}
    with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as fh:
        yaml.safe_dump(override, fh)
    cmd = ["docker", "compose", "-p", project, "--project-directory", workdir]
    for f in files.split(","):
        cmd += ["-f", f]
    cmd += ["-f", fh.name, "up", "-d", "--no-deps", "--no-build", "--force-recreate", service]
    try:
        run(cmd, dry)
    finally:
        os.unlink(fh.name)


def step_http_load(step: dict, dry: bool) -> None:
    args = [
        "--url", step["url"], "--rps", str(step.get("rps", 10)),
        "--seconds", str(step.get("seconds", 30)), "--method", step.get("method", "GET"),
        "--concurrency", str(step.get("concurrency", 32)),
    ]  # fmt: skip
    cmd = [
        "docker", "run", "--rm", "--network", LOAD_NETWORK,
        "-v", f"{LOAD_SCRIPT}:/load.py:ro", LOAD_IMAGE, "python", "-u", "/load.py", *args,
    ]  # fmt: skip
    run(cmd, dry)


def execute(scenario: dict, phase: str, dry: bool) -> None:
    project = scenario["project"]
    steps = scenario.get(phase) or []
    log(f"{phase} '{scenario['name']}' ({len(steps)} steps)")
    for i, step in enumerate(steps, 1):
        kind = step["type"]
        if kind not in STEP_TYPES:
            raise ValueError(f"unknown step type {kind!r}")
        log(f"step {i}/{len(steps)}: {kind}")
        container = container_for(project, step["service"]) if "service" in step else None
        if kind == "exec":
            flags = ["-d"] if step.get("detach") else []
            run(["docker", "exec", *flags, container, *step["cmd"]], dry,
                check=not step.get("ignore_errors", False))  # fmt: skip
        elif kind == "stop_container":
            run(["docker", "stop", "-t", str(step.get("timeout", 10)), container], dry)
        elif kind == "kill_container":
            run(["docker", "kill", "-s", step.get("signal", "SIGKILL"), container], dry)
        elif kind == "start_container":
            run(["docker", "start", container], dry)
        elif kind == "sleep":
            log(f"sleeping {step['seconds']}s")
            if not dry:
                time.sleep(float(step["seconds"]))
        elif kind == "http_load":
            step_http_load(step, dry)
        elif kind == "set_env_and_recreate":
            step_set_env_and_recreate(container, step.get("env") or {}, dry)
    log(f"{phase} '{scenario['name']}' done")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("command", choices=["list", "show", "inject", "recover"])
    ap.add_argument("scenario", nargs="?")
    ap.add_argument("--dry-run", action="store_true", help="print the commands only")
    ap.add_argument("--json", action="store_true", help="list as JSON")
    a = ap.parse_args()

    scenarios = load_scenarios()
    if a.command == "list":
        if a.json:
            keys = ["name", "title", "description", "project", "expected_alerts", "expected_fix"]
            print(json.dumps([{k: s.get(k) for k in keys} for s in scenarios.values()], indent=2))
            return 0
        for s in scenarios.values():
            alerts = ", ".join(s.get("expected_alerts") or [])
            print(f"{s['name']:<18} {s['title']:<42} alerts: {alerts:<40} fix: {s['expected_fix']}")
        return 0
    if not a.scenario or a.scenario not in scenarios:
        print(f"unknown scenario {a.scenario!r}; choose from: {', '.join(scenarios)}")
        return 2
    scenario = scenarios[a.scenario]
    if a.command == "show":
        print(yaml.safe_dump(scenario, sort_keys=False))
        return 0
    try:
        execute(scenario, "inject" if a.command == "inject" else "recover", a.dry_run)
    except Exception as exc:  # noqa: BLE001
        log(f"FAILED: {exc}")
        return 1
    if a.command == "inject":
        alerts = ", ".join(scenario.get("expected_alerts") or [])
        log(f"expected alerts: {alerts}. Watch: make status / http://localhost:9090/alerts")
        log(f"undo with: make recover SCENARIO={scenario['name']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
