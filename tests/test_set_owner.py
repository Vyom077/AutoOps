"""scripts/set-owner.sh moves every owner/repository reference to a new home."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def copy_tree(dst: Path) -> None:
    files = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    for raw in files:
        if not raw:
            continue
        src = ROOT / raw.decode()
        if src.is_file():
            (dst / raw.decode()).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst / raw.decode())


def test_set_owner_rewrites_references(tmp_path):
    copy_tree(tmp_path)
    run = subprocess.run(
        ["sh", "scripts/set-owner.sh", "Acme-Corp", "Ops-Bot"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    text = "\n".join(
        p.read_text(errors="ignore")
        for p in tmp_path.rglob("*")
        if p.is_file() and p.name != "set-owner.sh" and "node_modules" not in p.parts
    )
    assert "datascience-spec" not in text
    assert "ghcr.io/acme-corp/ops-bot" in text  # GHCR needs lower case
    assert "raw.githubusercontent.com/Acme-Corp/Ops-Bot/main/install.sh" in text
    compose = (tmp_path / "deploy/docker-compose.yml").read_text()
    assert "ghcr.io/acme-corp/ops-bot}" in compose


def test_set_owner_dry_run_and_validation(tmp_path):
    copy_tree(tmp_path)
    before = (tmp_path / "install.sh").read_text()
    dry = subprocess.run(
        ["sh", "scripts/set-owner.sh", "x", "--dry-run"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert dry.returncode == 0 and "would update ./install.sh" in dry.stdout
    assert (tmp_path / "install.sh").read_text() == before
    bad = subprocess.run(
        ["sh", "scripts/set-owner.sh", "bad owner"], cwd=tmp_path, capture_output=True, text=True
    )
    assert bad.returncode == 2
