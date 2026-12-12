"""Rule-based grading of one RCA. Pure Python, no I/O.

Hard failures (score 0): the RCA does not match the schema (which includes the category), or it
names no service / a service the project does not have. Otherwise the score starts at 1 and
loses points per problem; one serious problem is enough to fall below the default threshold.

Calling no tool is fine when the collected evidence already shows the failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from autoops.schemas import RCA

LOW_CONFIDENCE = 0.4
PENALTY_UNGROUNDED = 0.4
PENALTY_LOW_CONFIDENCE = 0.35
PENALTY_NO_EVIDENCE = 0.35
PENALTY_REPEATED_CALL = 0.1
MIN_WORD_OVERLAP = 0.35
MIN_CITATION_MATCH = 0.5

_SIGNAL = re.compile(
    r"error|exception|traceback|fail|oom|out of memory|refused|timed? ?out|exited|unhealthy|"
    r"abnormal|killed|too many|denied|missing|slow|latency",
    re.IGNORECASE,
)
_EMPTY_FIELD = re.compile(r'"\w+"\s*:\s*(\[\]|\{\}|""|null|false|0(?![\d.]))')
_JSON_KEY = re.compile(r'"\w+"\s*:')
_QUOTED = re.compile(r"`([^`\n]{3,160})`|\"([^\"\n]{3,160})\"")
_CITED = re.compile(
    r"\b\w+(?:Error|Exception)\b|(?<![\w/])/[a-z][\w/-]{2,}|\b\d+\.\d+\b|\b\d{3,}\b"
)
_WORD = re.compile(r"[a-z][a-z_]{3,}")
_STOP = frozenset(
    "this that with from because which were have been into when then than every each their "
    "there these those after before while cause caused causes causing root service services "
    "fail fails failed failing failure requests request returns returning error errors "
    "evidence shows showing seen likely most could would should being does also only".split()
)


@dataclass
class EvalResult:
    score: float
    passed: bool
    reasons: list[str] = field(default_factory=list)


def _squash(text: str) -> str:
    return " ".join(text.replace('\\"', '"').replace("\\n", " ").lower().split())


def _grounding_problem(text: str, evidence: str) -> str | None:
    """Does the RCA talk about things that appear in the evidence? (A cheap proxy: it catches
    invented quotes, exception names, routes and numbers, and off-topic answers.)"""
    seen = _squash(evidence)
    citations = {a or b for a, b in _QUOTED.findall(text)} | set(_CITED.findall(text))
    if citations:
        missing = sorted(c for c in citations if _squash(c).rstrip(".") not in seen)
        if 1 - len(missing) / len(citations) < MIN_CITATION_MATCH:
            return "ungrounded_citations: " + ", ".join(missing[:3])
    words = set(_WORD.findall(text.lower())) - _STOP
    if words:
        overlap = sum(w[:5] in seen for w in words) / len(words)
        if overlap < MIN_WORD_OVERLAP:
            return f"explanation_not_in_evidence: {overlap:.0%} of its terms appear there"
    return None


def _shows_a_failure(evidence: str) -> bool:
    """Is there a concrete failure signal in the collected sections (not just the alert)?"""
    _, _, sections = evidence.partition("## ")
    body = _JSON_KEY.sub(" ", _EMPTY_FIELD.sub(" ", sections or evidence))
    return bool(_SIGNAL.search(body))


def score(
    rca: dict,
    *,
    services: list[str],
    tool_calls: list[str],
    evidence: str,
    threshold: float,
) -> EvalResult:
    try:
        parsed = RCA.model_validate(rca)
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) if e["loc"] else "rca" for e in exc.errors()})
        return EvalResult(0.0, False, [f"schema_invalid: {', '.join(fields)}"])
    hard: list[str] = []
    if not parsed.root_cause.strip() or not parsed.explanation.strip():
        hard.append("empty_root_cause_or_explanation")
    if not parsed.affected_services:
        hard.append("no_affected_service")
    unknown = [s for s in parsed.affected_services if services and s not in services]
    if unknown:
        hard.append(f"unknown_service: {', '.join(unknown)}")
    if hard:
        return EvalResult(0.0, False, hard)

    reasons: list[str] = []
    total = 1.0
    problem = _grounding_problem(f"{parsed.root_cause}\n{parsed.explanation}", evidence)
    if problem:
        total -= PENALTY_UNGROUNDED
        reasons.append(problem)
    if parsed.confidence < LOW_CONFIDENCE:
        total -= PENALTY_LOW_CONFIDENCE
        reasons.append(f"low_confidence: {parsed.confidence:.2f}")
    if not tool_calls and not _shows_a_failure(evidence):
        total -= PENALTY_NO_EVIDENCE
        reasons.append("concluded_without_evidence")
    if len(set(tool_calls)) < len(tool_calls):
        total -= PENALTY_REPEATED_CALL
        reasons.append("repeated_tool_call")
    total = round(max(0.0, total), 4)
    return EvalResult(total, total >= threshold, reasons)
