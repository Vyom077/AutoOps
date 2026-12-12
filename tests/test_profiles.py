import pytest

from autoops.profiles import Approval, ProfileRegistry, ProjectProfile


def test_demo_profile_loads(registry: ProfileRegistry):
    profile = registry.get("demo-target")
    assert profile is not None
    assert profile.services["api"].critical
    assert profile.service_for_container("/demo-target-redis") == "redis"


def test_allowed_actions(registry: ProfileRegistry):
    profile = registry.get("demo-target")
    actions = {(r.action, r.approval) for r in profile.allowed_actions("redis")}
    assert ("flush_redis_keys", Approval.HUMAN) in actions
    assert profile.allowed_actions("nonexistent") == []


def test_remediation_target_must_exist():
    with pytest.raises(ValueError, match="unknown services"):
        ProjectProfile.model_validate(
            {
                "project": "x",
                "services": {"api": {"container": "x-api"}},
                "remediation": [{"action": "restart_container", "targets": ["db"]}],
            }
        )


@pytest.mark.parametrize(
    "labels,expected",
    [
        ({"project": "demo-target", "service": "api"}, ("demo-target", "api")),
        ({"name": "demo-target-postgres"}, ("demo-target", "postgres")),
        ({"container": "/demo-target-redis"}, ("demo-target", "redis")),
        (
            {
                "container_label_com_docker_compose_project": "demo-target",
                "container_label_com_docker_compose_service": "qdrant",
            },
            ("demo-target", "qdrant"),
        ),
        ({"alertname": "Foo"}, (None, None)),
    ],
)
def test_resolve(registry: ProfileRegistry, labels, expected):
    assert registry.resolve(labels) == expected


def test_empty_dir(tmp_path):
    assert ProfileRegistry.load_dir(tmp_path).profiles == {}


def test_duplicate_project(tmp_path):
    body = "project: dup\nservices: {api: {container: a}}\n"
    (tmp_path / "a.yaml").write_text(body)
    (tmp_path / "b.yaml").write_text(body)
    with pytest.raises(ValueError, match="duplicate"):
        ProfileRegistry.load_dir(tmp_path)


def test_real_projects_dir_is_valid():
    """The live projects/ dir may change; it only has to load and validate."""
    from tests.conftest import REAL_PROJECTS

    registry = ProfileRegistry.load_dir(REAL_PROJECTS)
    for profile in registry.profiles.values():
        assert profile.services
        for rule in profile.remediation:
            assert set(rule.targets) <= set(profile.services)
