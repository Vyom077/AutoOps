"""Regression gate over the golden dataset (one case per chaos scenario).

    python -m autoops.triage_agent.evals.run_ci_eval --offline-mock

``--offline-mock`` replays the recorded model turns of each case through the real agent loop, the
real tools (on recorded container data) and the real evals: it guards the pipeline and grading,
not model quality, and needs no network or key. Without it, the configured model answers the
same cases.

Exit code: 0 = no regression, 1 = a case got worse than the baseline, 2 = could not run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from autoops.config import Settings
from autoops.llm.client import LLM, LLMResult
from autoops.profiles import ProjectProfile
from autoops.settings_store import RuntimeSettings
from autoops.tools.docker import ContainerInfo
from autoops.tools.health import HealthProber
from autoops.triage_agent.agent import diagnose, evaluate

HERE = Path(__file__).parent
TOLERANCE = 0.001


class ReplayLLM:
    """Answers with the recorded turns of one case, validated against the requested schema."""

    online = True
    last_error: str | None = None

    def __init__(self, turns: list[dict[str, Any]]):
        self.turns = list(turns)

    def model_for(self, role: str) -> str:
        return "replay"

    async def structured(self, role: str, system: str, user: str, schema: type) -> Any:
        if not self.turns:
            self.last_error = "no recorded turn left"
            return None
        try:
            return LLMResult(schema.model_validate(self.turns.pop(0)), "replay", None)
        except ValueError as exc:
            self.last_error = f"recorded turn does not match {schema.__name__}: {exc}"
            return None


class RecordedDocker:
    """Read-only Docker answering from a case's recorded data."""

    def __init__(self, fixtures: dict[str, Any]):
        self.fixtures = fixtures

    async def logs(self, name: str, tail: int = 200, **_: Any) -> list[str]:
        return list(self.fixtures.get("logs", {}).get(name, []))[-tail:]

    async def container_info(self, name: str) -> ContainerInfo:
        return ContainerInfo(name=name, **self.fixtures.get("containers", {}).get(name, {}))

    async def events(self, **_: Any) -> list[dict[str, Any]]:
        return []

    async def stats(self, name: str) -> None:
        return None

    async def exec(self, name: str, cmd: list[str]) -> tuple[int, str]:
        joined = " ".join(cmd)
        for needle, output in self.fixtures.get("exec", {}).get(name, {}).items():
            if needle in joined:
                return 0, output
        raise RuntimeError("no recorded output for this command")


def truth_checks(rca: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """What the RCA gets wrong compared with the scenario's ground truth."""
    wrong = []
    if rca["category"] != expected["category"]:
        wrong.append(f"category {rca['category']!r}, expected {expected['category']!r}")
    if expected["service"] not in rca["affected_services"]:
        wrong.append(f"affected {rca['affected_services']}, expected {expected['service']!r}")
    text = f"{rca['root_cause']} {rca['explanation']}".lower()
    for any_of in expected["keywords"]:
        if not any(k.lower() in text for k in any_of):
            wrong.append(f"does not mention any of {any_of}")
    return wrong


async def run_case(
    case: dict[str, Any], profile: ProjectProfile, env: Settings, llm: Any = None
) -> dict[str, Any]:
    """Diagnose and grade one case; without `llm` the recorded turns answer."""
    ctx: Any = SimpleNamespace(
        env=env,
        llm=llm or ReplayLLM(case["replay"]),
        docker=RecordedDocker(case.get("fixtures", {})),
        prometheus=None,
        prober=HealthProber(),
        knowledge=None,
        git=lambda _profile: None,
        profile=lambda _name: profile,
    )
    incident = {"id": f"eval-{case['id']}", "project": profile.project, **case["incident"]}
    try:
        diagnosis = await diagnose(
            ctx,
            {"incident": incident, "run": 1},
            heuristic=case.get("heuristic", {}),
            evidence=case["evidence"],
        )
    finally:
        await ctx.prober.aclose()
    if diagnosis is None:
        reason = f"no diagnosis: {ctx.llm.last_error or 'the agent returned nothing'}"
        return {"score": 0.0, "passed": False, "reasons": [reason], "tool_calls": []}
    graded = evaluate(ctx, diagnosis, evidence=case["evidence"], services=list(profile.services))
    wrong = truth_checks(diagnosis.rca, case["expected"])
    # half for the agent's own grade, half for agreeing with the ground truth
    truth = max(0.0, 1 - len(wrong) / (2 + len(case["expected"]["keywords"])))
    return {
        "score": round((graded.score + truth) / 2, 4),
        "passed": graded.passed and not wrong,
        "reasons": graded.reasons + wrong,
        "tool_calls": diagnosis.tool_calls,
    }


def compare(results: dict[str, dict], baseline: dict[str, Any]) -> list[str]:
    expected = baseline["cases"]
    out = [f"{name}: missing from the dataset" for name in expected if name not in results]
    for name, row in results.items():
        base = expected.get(name)
        if base is None:
            if not row["passed"]:
                out.append(f"{name}: new case fails")
        elif base["passed"] and not row["passed"]:
            out.append(f"{name}: passed in the baseline, fails now")
        elif row["score"] < base["score"] - TOLERANCE:
            out.append(f"{name}: score {row['score']:.3f} below baseline {base['score']:.3f}")
    return out


async def run(args: argparse.Namespace) -> int:
    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    profile = ProjectProfile.model_validate(dataset["profile"])
    llm = None
    if args.offline_mock:
        # independent of the local .env and AUTOOPS_* variables: same result everywhere
        env = Settings(
            _env_file=None,
            tracing="off",
            eval_judge=False,
            eval_threshold=0.7,
            agent_max_tool_calls=6,
        )
    else:
        env = Settings(eval_judge=False)
        llm = LLM(
            lambda: RuntimeSettings.from_env(env),
            base_url=env.openai_base_url,
            timeout=env.llm_timeout_seconds,
        )
        if not llm.online:
            print("No model is configured. Set an API key, or use --offline-mock.")
            return 2

    results = {c["id"]: await run_case(c, profile, env, llm) for c in dataset["cases"]}
    for name, row in results.items():
        print(f"{'PASS' if row['passed'] else 'FAIL'} {row['score']:.3f}  {name}")
        for reason in row["reasons"]:
            print(f"      {reason}")
    print(f"{sum(r['passed'] for r in results.values())}/{len(results)} cases passed")

    if args.report_out:
        Path(args.report_out).write_text(json.dumps(results, indent=2), encoding="utf-8")
    if args.update_baseline:
        cases = {n: {"passed": r["passed"], "score": r["score"]} for n, r in results.items()}
        Path(args.baseline).write_text(
            json.dumps({"cases": cases}, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        print(f"Baseline written to {args.baseline}")
        return 0
    regressions = compare(results, json.loads(Path(args.baseline).read_text(encoding="utf-8")))
    for line in regressions:
        print(f"REGRESSION {line}")
    return 1 if regressions else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden-dataset regression gate.")
    parser.add_argument("--offline-mock", action="store_true", help="replay recorded turns")
    parser.add_argument("--dataset", default=str(HERE / "golden_dataset.json"))
    parser.add_argument("--baseline", default=str(HERE / "approved_baseline.json"))
    parser.add_argument("--report-out", default="", help="write the results as JSON")
    parser.add_argument("--update-baseline", action="store_true")
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
