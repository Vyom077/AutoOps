"""install.sh / upgrade.sh / uninstall.sh against a FAKE `docker` and `curl` on PATH (offline),
plus invariants of the shipped compose files."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$1" in
  info)
    [ -z "${FAKE_DAEMON_DOWN:-}" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
    exit 0 ;;
  inspect) echo "9.9.9"; exit 0 ;;
  network) exit "${FAKE_NETWORK_RC:-0}" ;;
  compose)
    shift
    case "$1" in
      version)
        [ -z "${FAKE_NO_COMPOSE:-}" ] || exit 1
        echo "Docker Compose version v2.99.0"; exit 0 ;;
      pull) [ -z "${FAKE_PULL_FAILS:-}" ] || { echo "denied" >&2; exit 1; }; exit 0 ;;
      ps) echo "abc123"; exit 0 ;;
      exec)
        case "$*" in
          *"cat /data/admin-password"*) printf '%s\\n' "${FAKE_PASSWORD-s3cret-pass}" ;;
        esac
        exit 0 ;;
      *) exit 0 ;;
    esac ;;
esac
exit 0
"""

FAKE_CURL = """#!/bin/sh
# curl -fsSL [-H hdr] -o DEST URL : serve files from the repo, by the path after /<ref>/
dest=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) dest="$2"; shift 2 ;;
    -H) echo "HEADER $2" >> "$FAKE_LOG"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
echo "CURL $url" >> "$FAKE_LOG"
[ -z "${FAKE_CURL_FAILS:-}" ] || exit 22
rel="${url#*/deploy/}"
[ "$rel" != "$url" ] || exit 22
cp "$FAKE_REPO/deploy/$rel" "$dest"
"""

TOOLS = [
    "sh", "grep", "head", "od", "tr", "cut", "mv", "chmod", "cp", "mkdir", "cat", "sleep",
    "rm", "tail", "hostname", "dirname", "sed", "awk", "uname", "id", "env", "test", "printf",
]  # fmt: skip


def _write_exe(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def sandbox(tmp_path: Path):
    """A PATH with a fake docker + curl in front of the real coreutils."""
    fake = tmp_path / "fakebin"
    fake.mkdir()
    _write_exe(fake / "docker", FAKE_DOCKER)
    _write_exe(fake / "curl", FAKE_CURL)
    log = tmp_path / "calls.log"
    log.write_text("")

    def run(
        script: str, *args: str, stdin: str = "", env: dict | None = None, path: str | None = None
    ):
        e = {
            "PATH": path if path is not None else f"{fake}:{os.environ['PATH']}",
            "HOME": str(tmp_path / "home"),
            "FAKE_LOG": str(log),
            "FAKE_REPO": str(ROOT),
            "AUTOOPS_WAIT_SECONDS": "4",
            "LC_ALL": "C",
        }
        e.update(env or {})
        return subprocess.run(
            ["sh", str(ROOT / script), *args],
            input=stdin, capture_output=True, text=True, env=e, timeout=60, check=False,
        )  # fmt: skip

    run.log = lambda: log.read_text()  # type: ignore[attr-defined]
    run.fake = fake  # type: ignore[attr-defined]
    run.tmp = tmp_path  # type: ignore[attr-defined]
    return run


def _env(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


# ------------------------------------------------------------------ install.sh


def test_install_happy_path(sandbox):
    d = sandbox.tmp / "ao"
    r = sandbox("install.sh", "--dir", str(d))
    assert r.returncode == 0, r.stderr
    assert (d / "docker-compose.yml").read_text() == (DEPLOY / "docker-compose.yml").read_text()
    env = _env(d / ".env")
    assert re.fullmatch(r"[0-9a-f]{64}", env["AUTOOPS_SECRET_KEY"])
    assert oct((d / ".env").stat().st_mode & 0o777) == "0o600"
    log = sandbox.log()
    assert "compose pull" in log and "compose up -d" in log
    assert "/main/deploy/docker-compose.yml" in log
    assert "http://localhost:8000" in r.stdout
    assert "s3cret-pass" in r.stdout
    assert "Add project" in r.stdout
    assert "WARNING" not in r.stderr  # loopback by default
    assert not (d / "docker-compose.full.yml").exists()


def test_install_default_dir_is_home_autoops(sandbox):
    r = sandbox("install.sh", "--no-start")
    assert r.returncode == 0, r.stderr
    assert (sandbox.tmp / "home" / "autoops" / ".env").is_file()


@pytest.mark.parametrize(
    ("env", "needle"),
    [
        ({"FAKE_NO_COMPOSE": "1"}, "Compose v2"),
        ({"FAKE_DAEMON_DOWN": "1"}, "Docker daemon"),
    ],
)
def test_install_refuses_when_docker_unusable(sandbox, env, needle):
    d = sandbox.tmp / "ao"
    r = sandbox("install.sh", "--dir", str(d), env=env)
    assert r.returncode != 0
    assert needle in r.stderr
    assert not (d / ".env").exists()


def test_install_refuses_without_docker(sandbox):
    tools = sandbox.tmp / "tools"
    tools.mkdir()
    for t in TOOLS:
        p = shutil.which(t)
        if p:
            (tools / t).symlink_to(p)
    r = sandbox("install.sh", "--dir", str(sandbox.tmp / "ao"), path=str(tools))
    assert r.returncode != 0
    assert "Docker is not installed" in r.stderr


def test_install_is_idempotent_and_keeps_env(sandbox):
    d = sandbox.tmp / "ao"
    assert sandbox("install.sh", "--dir", str(d)).returncode == 0
    first = _env(d / ".env")["AUTOOPS_SECRET_KEY"]
    with (d / ".env").open("a") as f:
        f.write("AUTOOPS_MODE=autonomous\n")
    r = sandbox("install.sh", "--dir", str(d))
    assert r.returncode == 0, r.stderr
    env = _env(d / ".env")
    assert env["AUTOOPS_SECRET_KEY"] == first
    assert env["AUTOOPS_MODE"] == "autonomous"
    assert "Keeping your existing" in r.stdout
    assert "s3cret-pass" in r.stdout
    assert len(re.findall(r"^AUTOOPS_SECRET_KEY=", (d / ".env").read_text(), re.M)) == 1


def test_install_uses_password_from_env_file(sandbox):
    d = sandbox.tmp / "ao"
    d.mkdir()
    (d / ".env").write_text("AUTOOPS_ADMIN_PASSWORD=my-own-pass\n")
    r = sandbox("install.sh", "--dir", str(d))
    assert r.returncode == 0, r.stderr
    assert "my-own-pass" in r.stdout
    assert "s3cret-pass" not in r.stdout


def test_install_full(sandbox):
    d = sandbox.tmp / "ao"
    r = sandbox("install.sh", "--dir", str(d), "--full")
    assert r.returncode == 0, r.stderr
    assert _env(d / ".env")["COMPOSE_FILE"] == "docker-compose.yml:docker-compose.full.yml"
    assert (d / "docker-compose.full.yml").is_file()
    for f in ("prometheus.yml", "alerts.yml", "alertmanager.yml"):
        assert (d / "monitoring" / f).is_file()
    # a plain re-run keeps the monitoring stack
    assert sandbox("install.sh", "--dir", str(d)).returncode == 0
    assert "docker-compose.full.yml" in _env(d / ".env")["COMPOSE_FILE"]


def test_install_version_and_ref(sandbox):
    d = sandbox.tmp / "ao"
    r = sandbox("install.sh", "--dir", str(d), "--version", "v1.2.3", "--ref", "v1.2.3")
    assert r.returncode == 0, r.stderr
    assert _env(d / ".env")["AUTOOPS_VERSION"] == "1.2.3"
    assert "/v1.2.3/deploy/docker-compose.yml" in sandbox.log()


def test_install_bind_all_warns_loudly(sandbox):
    d = sandbox.tmp / "ao"
    r = sandbox("install.sh", "--dir", str(d), "--bind", "0.0.0.0", "--host", "ops.example.com")
    assert r.returncode == 0, r.stderr
    assert "WARNING" in r.stderr and "login is the ONLY protection" in r.stderr
    env = _env(d / ".env")
    assert env["AUTOOPS_BIND"] == "0.0.0.0"
    assert env["AUTOOPS_DASHBOARD_URL"] == "http://ops.example.com:8000"
    assert "http://ops.example.com:8000" in r.stdout


def test_install_llm_key_and_no_start(sandbox):
    d = sandbox.tmp / "ao"
    r = sandbox("install.sh", "--dir", str(d), "--llm-key", "sk-test_123-abc", "--no-start")
    assert r.returncode == 0, r.stderr
    assert _env(d / ".env")["AUTOOPS_OPENAI_API_KEY"] == "sk-test_123-abc"
    assert "compose up" not in sandbox.log() and "compose pull" not in sandbox.log()
    assert "docker compose up -d" in r.stdout  # tells the user how to start


def test_install_rejects_unsafe_values(sandbox):
    r = sandbox("install.sh", "--dir", str(sandbox.tmp / "ao"), "--llm-key", "sk x'y")
    assert r.returncode != 0


def test_install_private_repo_token_header(sandbox):
    r = sandbox(
        "install.sh",
        "--dir",
        str(sandbox.tmp / "ao"),
        "--no-start",
        env={"GITHUB_TOKEN": "ghp_abc"},
    )
    assert r.returncode == 0, r.stderr
    assert "HEADER Authorization: token ghp_abc" in sandbox.log()


def test_install_download_failure_is_explained(sandbox):
    r = sandbox("install.sh", "--dir", str(sandbox.tmp / "ao"), env={"FAKE_CURL_FAILS": "1"})
    assert r.returncode != 0
    assert "could not download" in r.stderr and "GITHUB_TOKEN" in r.stderr


def test_install_pull_failure_mentions_login(sandbox):
    r = sandbox("install.sh", "--dir", str(sandbox.tmp / "ao"), env={"FAKE_PULL_FAILS": "1"})
    assert r.returncode != 0
    assert "docker login ghcr.io" in r.stderr


def test_install_custom_raw_url(sandbox):
    sandbox(
        "install.sh",
        "--dir",
        str(sandbox.tmp / "ao"),
        "--no-start",
        env={"AUTOOPS_RAW_URL": "https://mirror.test/x"},
    )
    assert "https://mirror.test/x/main/deploy/docker-compose.yml" in sandbox.log()


def test_install_unknown_option(sandbox):
    assert sandbox("install.sh", "--bogus").returncode == 2


# ------------------------------------------------------------------ upgrade.sh


def test_upgrade_pulls_recreates_and_keeps_env(sandbox):
    d = sandbox.tmp / "ao"
    assert sandbox("install.sh", "--dir", str(d)).returncode == 0
    before = (d / ".env").read_text()
    r = sandbox("upgrade.sh", "--dir", str(d))
    assert r.returncode == 0, r.stderr
    assert (d / ".env").read_text() == before
    log = sandbox.log()
    assert log.count("compose pull") == 2 and "up -d --remove-orphans" in log
    assert "Version: 9.9.9" in r.stdout


def test_upgrade_version_switch_and_missing_install(sandbox):
    d = sandbox.tmp / "ao"
    assert sandbox("upgrade.sh", "--dir", str(d)).returncode != 0
    assert sandbox("install.sh", "--dir", str(d), "--no-start").returncode == 0
    r = sandbox("upgrade.sh", "--dir", str(d), "--version", "2.0.0", "--no-compose")
    assert r.returncode == 0, r.stderr
    assert _env(d / ".env")["AUTOOPS_VERSION"] == "2.0.0"


# ------------------------------------------------------------------ uninstall.sh


def _installed(sandbox) -> Path:
    d = sandbox.tmp / "ao"
    assert sandbox("install.sh", "--dir", str(d), "--no-start").returncode == 0
    return d


def test_uninstall_keeps_data_by_default(sandbox):
    d = _installed(sandbox)
    r = sandbox("uninstall.sh", "--dir", str(d))
    assert r.returncode == 0, r.stderr
    log = sandbox.log()
    assert "compose down --remove-orphans" in log
    assert "--volumes" not in log and "network rm" not in log
    assert "kept" in r.stdout and "left alone" in r.stdout


def test_uninstall_purge_needs_typed_confirmation(sandbox):
    d = _installed(sandbox)
    assert sandbox("uninstall.sh", "--dir", str(d), "--purge", stdin="no\n").returncode != 0
    assert sandbox("uninstall.sh", "--dir", str(d), "--purge", stdin="").returncode != 0
    assert "compose down" not in sandbox.log()
    r = sandbox("uninstall.sh", "--dir", str(d), "--purge", stdin="delete\n")
    assert r.returncode == 0, r.stderr
    assert "compose down --volumes" in sandbox.log()


def test_uninstall_purge_yes_and_network_removal(sandbox):
    d = _installed(sandbox)
    r = sandbox("uninstall.sh", "--dir", str(d), "--purge", "--yes", "--remove-network")
    assert r.returncode == 0, r.stderr
    log = sandbox.log()
    assert "compose down --volumes" in log and "network rm autoops-net" in log


def test_uninstall_without_install(sandbox):
    assert sandbox("uninstall.sh", "--dir", str(sandbox.tmp / "nope")).returncode != 0


# ------------------------------------------------------------------ compose invariants


def _lite() -> dict:
    return yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())


def test_lite_compose_shape():
    c = _lite()
    assert set(c["services"]) == {"autoops"}
    api = c["services"]["autoops"]
    assert any(str(v).endswith(":/var/run/docker.sock") for v in api["volumes"])
    assert any(str(v).startswith("autoops-data:/data") for v in api["volumes"])
    assert "autoops-data" in c["volumes"]
    for svc in (api,):
        assert svc["restart"] == "unless-stopped"
        assert "healthcheck" in svc
        for p in svc["ports"]:
            assert str(p).startswith("${AUTOOPS_BIND:-127.0.0.1}:"), p
    assert "ghcr.io/datascience-spec/autoops-vyom" in api["image"]
    assert api["image"].endswith(":${AUTOOPS_VERSION:-latest}")
    assert "build" not in api
    body = "\n".join(
        ln.split("#", 1)[0]
        for ln in (DEPLOY / "docker-compose.yml").read_text().lower().splitlines()
    )
    for heavy in ("postgres", "qdrant", "prometheus", "alertmanager", "cadvisor"):
        assert heavy not in body, heavy
    assert not {"postgres", "qdrant", "prometheus", "alertmanager", "cadvisor"} & set(c["services"])


def test_full_compose_adds_monitoring_behind_profiles():
    f = yaml.safe_load((DEPLOY / "docker-compose.full.yml").read_text())
    assert {"prometheus", "alertmanager", "cadvisor", "postgres", "qdrant"} <= set(f["services"])
    assert f["services"]["postgres"]["profiles"] == ["postgres"]
    assert f["services"]["qdrant"]["profiles"] == ["qdrant"]
    for name in ("prometheus", "alertmanager", "cadvisor"):
        assert "profiles" not in f["services"][name]
        for p in f["services"][name]["ports"]:
            assert str(p).startswith("${AUTOOPS_BIND:-127.0.0.1}:")
    for vol in f["services"]["prometheus"]["volumes"] + f["services"]["alertmanager"]["volumes"]:
        if str(vol).startswith("./"):
            assert (DEPLOY / str(vol).split(":")[0]).is_file(), vol


def _contract_vars() -> set[str]:
    text = (ROOT / "docs" / "DESIGN_V2.md").read_text()
    section = text.split("## Environment contract", 1)[1].split("\n## ", 1)[0]
    names = set(re.findall(r"^\| `([A-Z][A-Z0-9_]+)` \|", section, flags=re.M))
    assert len(names) > 15
    return {"AUTOOPS_" + n for n in names}


PACKAGING_ONLY = {
    "AUTOOPS_IMAGE_REPO", "AUTOOPS_VERSION", "AUTOOPS_BIND", "AUTOOPS_API_PORT",
    "AUTOOPS_DOCKER_SOCKET",
}  # fmt: skip


def _config_vars() -> set[str]:
    from autoops.config import Settings

    return {"AUTOOPS_" + n.upper() for n in Settings.model_fields}


def test_every_autoops_variable_is_in_the_contract_or_config():
    known = _contract_vars() | _config_vars() | PACKAGING_ONLY
    used: set[str] = set()
    for name in ("docker-compose.yml", "docker-compose.full.yml", ".env.example"):
        used |= set(re.findall(r"AUTOOPS_[A-Z][A-Z0-9_]*", (DEPLOY / name).read_text()))
    unknown = used - known
    assert not unknown, f"not in docs/DESIGN_V2.md or autoops/config.py: {sorted(unknown)}"


def test_env_example_documents_the_whole_contract():
    text = (DEPLOY / ".env.example").read_text()
    missing = [v for v in sorted(_contract_vars()) if v not in text]
    assert not missing, missing
    # secrets stay unset
    for line in text.splitlines():
        if re.match(
            r"^(AUTOOPS_(ADMIN_PASSWORD|SECRET_KEY|API_TOKEN|WEBHOOK_TOKEN|OPENAI_API_KEY|GITHUB_TOKEN))=",
            line,
        ):
            pytest.fail(f"secret set in template: {line}")


def test_scripts_are_posix_sh_and_executable():
    for name in ("install.sh", "upgrade.sh", "uninstall.sh"):
        p = ROOT / name
        first = p.read_text().splitlines()[0]
        assert first == "#!/bin/sh"
        assert os.access(p, os.X_OK)
        assert subprocess.run(["sh", "-n", str(p)], check=False).returncode == 0
        assert "[[" not in p.read_text()
