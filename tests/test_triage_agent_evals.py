"""Deterministic evals and the golden-dataset regression gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from autoops.profiles import ProfileRegistry
from autoops.triage_agent.evals import deterministic, run_ci_eval

ROOT = Path(__file__).resolve().parents[1]
DATASET = json.loads((run_ci_eval.HERE / "golden_dataset.json").read_text(encoding="utf-8"))
EVIDENCE = (
    "Alert: HighErrorRate\n\n## logs\napi: OOM command not allowed when used memory > 'maxmemory'"
)
GOOD = {
    "root_cause": "Redis reached maxmemory.",
    "explanation": "The api logs `OOM command not allowed`.",
    "confidence": 0.9,
    "category": "resource_exhaustion",
    "affected_services": ["redis"],
}


def grade(rca=GOOD, *, evidence=EVIDENCE, tool_calls=()):
    return deterministic.score(
        rca,
        services=["api", "redis"],
        tool_calls=list(tool_calls),
        evidence=evidence,
        threshold=0.7,
    )


def test_good_diagnosis_passes_without_tool_calls():
    assert grade() == deterministic.EvalResult(1.0, True, [])


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"category": "gremlins"}, "schema_invalid"),
        ({"confidence": 3}, "schema_invalid"),
        ({"affected_services": ["mainframe"]}, "unknown_service"),
        ({"affected_services": []}, "no_affected_service"),
        ({"confidence": 0.2}, "low_confidence"),
        (
            {"explanation": "`KernelPanicError` in /var/disk after 9000 writes."},
            "ungrounded_citations",
        ),
        (
            {
                "root_cause": "Certificate expiry broke the payment gateway handshake.",
                "explanation": "Nobody renewed the certificate before the weekend.",
            },
            "explanation_not_in_evidence",
        ),
    ],
)
def test_bad_diagnosis_fails(change, reason):
    result = grade({**GOOD, **change})
    assert not result.passed
    assert any(r.startswith(reason) for r in result.reasons), result.reasons


def test_thin_evidence_needs_a_tool_call():
    thin = 'Alert: HighErrorRate\n\n## logs\n{"signals": [], "error_lines": 0}'
    assert "concluded_without_evidence" in grade(evidence=thin).reasons
    assert "concluded_without_evidence" not in grade(evidence=thin, tool_calls=["x()"]).reasons


def test_repeated_calls_cost_a_little():
    result = grade(tool_calls=["get_logs(api)", "get_logs(api)"])
    assert result.passed and result.score == 0.9


def test_dataset_follows_the_chaos_scenarios_and_the_real_profile():
    scenarios = {
        yaml.safe_load(f.read_text(encoding="utf-8"))["name"]
        for f in (ROOT / "chaos" / "scenarios").glob("*.yaml")
    }
    assert {c["scenario"] for c in DATASET["cases"]} == scenarios
    real = ProfileRegistry.load_dir(ROOT / "projects").get("demo-target")
    assert {n: (s["container"], s["type"]) for n, s in DATASET["profile"]["services"].items()} == {
        n: (s.container, s.type) for n, s in real.services.items()
    }


def test_offline_gate_passes(tmp_path):
    report = tmp_path / "report.json"
    assert run_ci_eval.main(["--offline-mock", "--report-out", str(report)]) == 0
    results = json.loads(report.read_text(encoding="utf-8"))
    assert all(r["passed"] for r in results.values())
    assert results["pg-conn-exhaust"]["tool_calls"] == ["inspect_datastore(postgres)"]


def _wrong_category(case):
    case["replay"][-1]["rca"]["category"] = "network"


def _wrong_service(case):
    case["replay"][-1]["rca"]["affected_services"] = ["web"]


def _wrong_story(case):
    case["replay"][-1]["rca"].update(
        root_cause="An expired TLS certificate broke the handshake.",
        explanation="`CertificateExpiredError` on port 8443.",
    )


def _no_answer(case):
    case["replay"] = []


def _removed(case):
    case["id"] = "renamed"


@pytest.mark.parametrize(
    "sabotage", [_wrong_category, _wrong_service, _wrong_story, _no_answer, _removed]
)
def test_a_wrong_rca_fails_the_gate(tmp_path, capsys, sabotage):
    data = json.loads(json.dumps(DATASET))
    sabotage(next(c for c in data["cases"] if c["id"] == "redis-oom"))
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run_ci_eval.main(["--offline-mock", "--dataset", str(path)]) == 1
    assert "REGRESSION redis-oom" in capsys.readouterr().out
