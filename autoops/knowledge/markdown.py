"""Postmortem markdown: parse seed files (YAML frontmatter + sections) and render documents."""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from autoops.schemas import CATEGORIES

SEED_NAMESPACE = uuid.UUID("6f1d3c52-8a4e-4f0b-9a65-2f1f5d7a0c11")
_SECTION = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_SECTION_KEYS = {
    "symptoms": "symptoms",
    "symptom": "symptoms",
    "root cause": "root_cause",
    "rootcause": "root_cause",
    "cause": "root_cause",
    "resolution": "resolution",
    "fix": "resolution",
    "remediation": "resolution",
}


@dataclass
class ParsedPostmortem:
    id: str
    title: str
    project: str | None
    service: str | None
    category: str
    tags: list[str]
    symptoms: str
    root_cause: str
    resolution: str
    markdown: str
    content_hash: str
    extra: dict[str, Any] = field(default_factory=dict)


def normalize_category(value: Any) -> str:
    value = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return value if value in CATEGORIES else "unknown"


def _tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    return [str(t).strip() for t in value if str(t).strip()]


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if text.startswith("---"):
        parts = text.split("\n---", 1)
        if len(parts) == 2:
            head = parts[0][3:]
            body = parts[1].split("\n", 1)[1] if "\n" in parts[1] else ""
            meta = yaml.safe_load(head) or {}
            if isinstance(meta, dict):
                return meta, body
    return {}, text


def sections(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    matches = list(_SECTION.finditer(body))
    for i, m in enumerate(matches):
        key = _SECTION_KEYS.get(m.group(1).strip().lower().rstrip(":"))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        if key and key not in out:
            out[key] = body[m.end() : end].strip()
    return out


def parse_postmortem_file(path: Path) -> ParsedPostmortem:
    text = path.read_text(encoding="utf-8")
    meta, body = split_frontmatter(text)
    secs = sections(body)
    title = str(meta.get("title") or "").strip()
    if not title:
        heading = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = heading.group(1).strip() if heading else path.stem.replace("-", " ")
    return ParsedPostmortem(
        id=str(uuid.uuid5(SEED_NAMESPACE, path.stem)),
        title=title,
        project=(str(meta["project"]) if meta.get("project") else None),
        service=(str(meta["service"]) if meta.get("service") else None),
        category=normalize_category(meta.get("category")),
        tags=_tags(meta.get("tags")),
        symptoms=secs.get("symptoms", ""),
        root_cause=secs.get("root_cause", ""),
        resolution=secs.get("resolution", ""),
        markdown=text,
        content_hash=hashlib.sha256(text.encode()).hexdigest(),
        extra=meta,
    )


def render_markdown(
    title: str,
    symptoms: str,
    root_cause: str,
    resolution: str,
    *,
    project: str | None = None,
    service: str | None = None,
    category: str = "unknown",
    tags: list[str] | None = None,
    timeline: list[str] | None = None,
) -> str:
    meta = {
        "title": title,
        "project": project,
        "service": service,
        "category": category,
        "tags": tags or [],
    }
    front = yaml.safe_dump(meta, sort_keys=False).strip()
    parts = [
        f"---\n{front}\n---",
        f"# {title}",
        f"## Symptoms\n\n{symptoms.strip() or '-'}",
        f"## Root cause\n\n{root_cause.strip() or '-'}",
        f"## Resolution\n\n{resolution.strip() or '-'}",
    ]
    if timeline:
        parts.append("## Timeline\n\n" + "\n".join(f"- {t}" for t in timeline))
    return "\n\n".join(parts) + "\n"
