"""Recreating a container with a new image must let the NEW image's defaults apply.

A container's inspected config merges its image's defaults (CMD, ENTRYPOINT, ENV, ...) with what
the user set. Copying all of it made a rebuilt image's new CMD ignored (found by running a real
deploy on a real daemon). Only the user's part is kept; this is the regression test."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from autoops.tools.docker import DockerTool

OLD_IMAGE = {
    "Image": "demo-api:old",
    "Cmd": ["sh", "-c", "echo v1"],
    "Entrypoint": None,
    "Env": ["PATH=/usr/bin", "APP_MODE=old"],
    "WorkingDir": "/app",
    "User": "",
    "Healthcheck": None,
}


class FakeApi:
    def __init__(self, container_config: dict[str, Any]):
        self.container_config = container_config
        self.created: dict[str, Any] = {}
        self.calls: list[str] = []

    def inspect_container(self, name: str) -> dict[str, Any]:
        return {
            "Image": "sha256:old",
            "Config": self.container_config,
            "HostConfig": {"PortBindings": {"8000/tcp": [{"HostPort": "8000"}]}},
            "NetworkSettings": {"Networks": {"shop_default": {"Aliases": ["api"]}}},
        }

    def inspect_image(self, ref: str) -> dict[str, Any]:
        return {"Config": OLD_IMAGE}

    def stop(self, name: str, timeout: int = 10) -> None:
        self.calls.append("stop")

    def rename(self, name: str, new: str) -> None:
        self.calls.append("rename")

    def create_container(self, **kwargs: Any) -> dict[str, str]:
        self.created = kwargs
        return {"Id": "new-id"}

    def connect_container_to_network(self, *a: Any, **k: Any) -> None:
        pass

    def start(self, name: str) -> None:
        self.calls.append("start")

    def remove_container(self, name: str, force: bool = False) -> None:
        self.calls.append("remove")


def tool(config: dict[str, Any]) -> tuple[DockerTool, FakeApi]:
    api = FakeApi(config)
    t = DockerTool()
    t._client = SimpleNamespace(
        api=api, images=SimpleNamespace(list=lambda **k: [object()], pull=lambda *a: None)
    )
    return t, api


def test_new_image_defaults_apply_and_the_users_settings_survive():
    config = {
        **OLD_IMAGE,
        "Env": [*OLD_IMAGE["Env"], "DATABASE_URL=postgres://db/app"],  # set by the user / compose
        "Labels": {"com.docker.compose.service": "api"},
    }
    t, api = tool(config)
    t._recreate_sync("demo-api", "demo-api:latest", None)
    made = api.created
    assert made["command"] is None  # the image's CMD, not the old one copied over
    assert made["entrypoint"] is None and made["working_dir"] is None
    assert made["environment"] == [
        "DATABASE_URL=postgres://db/app"
    ]  # APP_MODE comes from the new image
    assert made["labels"]["com.docker.compose.service"] == "api"
    assert made["host_config"]["PortBindings"]  # ports and networks are kept
    assert made["image"] == "demo-api:latest"


def test_a_command_the_user_chose_is_kept():
    config = {**OLD_IMAGE, "Cmd": ["uvicorn", "app:app", "--port", "9000"], "Labels": {}}
    t, api = tool(config)
    t._recreate_sync("demo-api", "demo-api:latest", None)
    assert api.created["command"] == ["uvicorn", "app:app", "--port", "9000"]


def test_without_a_new_image_the_config_is_copied_as_before():
    t, api = tool({**OLD_IMAGE, "Labels": {}})
    t._recreate_sync("demo-api", None, {"EXTRA": "1"})
    assert api.created["command"] == ["sh", "-c", "echo v1"]
    assert "EXTRA=1" in api.created["environment"] and "APP_MODE=old" in api.created["environment"]
