"""Docker telemetry + actions. Wraps the (blocking) Docker SDK in worker threads.

`DockerTool` is the interface the rest of AutoOps uses; tests substitute a fake with the same
async methods (see tests/fakes.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

COMPOSE_PROJECT = "com.docker.compose.project"
COMPOSE_SERVICE = "com.docker.compose.service"
SCALED_LABEL = "autoops.scaled-from"


@dataclass
class ContainerInfo:
    name: str
    id: str = ""
    state: str = "unknown"  # running | exited | restarting | paused | created | dead
    health: str = "none"  # healthy | unhealthy | starting | none
    restart_count: int = 0
    image: str | None = None
    image_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    exit_code: int | None = None
    oom_killed: bool = False
    created_at: datetime | None = None
    labels: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    workdir: str | None = None  # the image's WORKDIR (maps stack-trace paths to repo files)
    networks: list[str] = field(default_factory=list)  # names of the networks it is attached to

    @property
    def compose_project(self) -> str | None:
        return self.labels.get(COMPOSE_PROJECT)

    @property
    def compose_service(self) -> str | None:
        return self.labels.get(COMPOSE_SERVICE)

    @property
    def uptime_seconds(self) -> float | None:
        if self.state != "running" or self.started_at is None:
            return None
        return max(0.0, (datetime.now(UTC) - self.started_at).total_seconds())


@dataclass
class ContainerStats:
    cpu_percent: float | None
    memory_bytes: int | None
    memory_limit_bytes: int | None


@dataclass
class ImageInfo:
    tag: str
    id: str
    created: datetime | None


class DockerError(RuntimeError):
    pass


class DockerAPI(Protocol):
    """What AutoOps needs from Docker. Implemented by DockerTool and test fakes."""

    async def ping(self) -> bool: ...
    async def container_info(self, name: str) -> ContainerInfo | None: ...
    async def list_containers(self, compose_project: str | None = None) -> list[ContainerInfo]: ...
    async def logs(
        self,
        name: str,
        tail: int = 200,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[str]: ...
    async def stats(self, name: str) -> ContainerStats | None: ...
    async def events(
        self, since: datetime, until: datetime | None = None, containers: list[str] | None = None
    ) -> list[dict[str, Any]]: ...
    def event_stream(self) -> AsyncIterator[dict[str, Any]]: ...
    async def restart(self, name: str, timeout: int = 10) -> None: ...
    async def start(self, name: str) -> None: ...
    async def stop(self, name: str, timeout: int = 10) -> None: ...
    async def kill(self, name: str, signal: str = "SIGKILL") -> None: ...
    async def exec(self, name: str, cmd: list[str] | str) -> tuple[int, str]: ...
    async def recreate(
        self, name: str, image: str | None = None, env: dict[str, str] | None = None
    ) -> str: ...
    async def scale(self, name: str, replicas: int) -> list[str]: ...
    async def build_image(
        self, context: bytes, tag: str, dockerfile: str, on_log: Callable[[str], None]
    ) -> str: ...
    async def pull_image(self, ref: str, on_log: Callable[[str], None]) -> str: ...
    async def images(self, repository: str) -> list[ImageInfo]: ...
    async def container_networks(self, container: str) -> list[str]: ...
    async def connect_network(self, container: str, network: str) -> None: ...
    async def disconnect_network(self, container: str, network: str) -> None: ...
    async def self_container_id(self) -> str | None: ...


# Networks AutoOps never joins or leaves on a project's behalf.
DEFAULT_NETWORKS = frozenset({"bridge", "host", "none"})
SHARED_NETWORK = "autoops-net"


def _parse_time(value: str | None) -> datetime | None:
    if not value or value.startswith("0001-01-01"):
        return None
    value = value.replace("Z", "+00:00")
    # docker uses nanoseconds; Python handles at most microseconds
    m = re.match(r"^([^.]+)\.(\d+)(.*)$", value)
    if m:
        value = f"{m.group(1)}.{m.group(2)[:6]}{m.group(3)}"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


parse_docker_time = _parse_time


def container_info_from_attrs(attrs: dict[str, Any]) -> ContainerInfo:
    state = attrs.get("State") or {}
    config = attrs.get("Config") or {}
    env: dict[str, str] = {}
    for item in config.get("Env") or []:
        key, _, value = item.partition("=")
        env[key] = value
    status = state.get("Status") or "unknown"
    return ContainerInfo(
        name=(attrs.get("Name") or "").lstrip("/"),
        id=attrs.get("Id", ""),
        state=status,
        health=((state.get("Health") or {}).get("Status")) or "none",
        restart_count=int(attrs.get("RestartCount") or 0),
        image=config.get("Image"),
        image_id=attrs.get("Image"),
        started_at=_parse_time(state.get("StartedAt")),
        finished_at=_parse_time(state.get("FinishedAt")),
        exit_code=state.get("ExitCode"),
        oom_killed=bool(state.get("OOMKilled")),
        created_at=_parse_time(attrs.get("Created")),
        labels=dict(config.get("Labels") or {}),
        env=env,
        workdir=config.get("WorkingDir") or None,
        networks=sorted((attrs.get("NetworkSettings") or {}).get("Networks") or {}),
    )


def compute_stats(raw: dict[str, Any]) -> ContainerStats:
    cpu = raw.get("cpu_stats") or {}
    pre = raw.get("precpu_stats") or {}
    cpu_percent: float | None = None
    try:
        cpu_delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        sys_delta = cpu["system_cpu_usage"] - pre["system_cpu_usage"]
        online = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or []) or 1
        if sys_delta > 0 and cpu_delta >= 0:
            cpu_percent = round(cpu_delta / sys_delta * online * 100.0, 2)
    except (KeyError, TypeError):
        cpu_percent = None
    mem = raw.get("memory_stats") or {}
    usage = mem.get("usage")
    if usage is not None:
        inner = mem.get("stats") or {}
        usage -= inner.get("inactive_file", inner.get("total_inactive_file", 0)) or 0
    return ContainerStats(
        cpu_percent=cpu_percent,
        memory_bytes=int(usage) if usage is not None else None,
        memory_limit_bytes=int(mem["limit"]) if mem.get("limit") else None,
    )


class DockerTool:
    """Real Docker implementation. The SDK client is created lazily."""

    def __init__(self, base_url: str | None = None, self_container: str | None = None):
        self._base_url = base_url
        self._client: Any = None
        self._lock = threading.Lock()
        self._self_hint = self_container
        self._self_id: str | None = None

    @property
    def client(self) -> Any:
        with self._lock:
            if self._client is None:
                import docker

                self._client = (
                    docker.DockerClient(base_url=self._base_url)
                    if self._base_url
                    else docker.from_env()
                )
            return self._client

    async def _run(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(fn, *args, **kwargs)

    def _get(self, name: str) -> Any:
        import docker.errors

        try:
            return self.client.containers.get(name)
        except docker.errors.NotFound as exc:
            raise DockerError(f"container '{name}' not found") from exc

    # ---- telemetry ----

    async def ping(self) -> bool:
        try:
            return bool(await self._run(lambda: self.client.ping()))
        except Exception:  # noqa: BLE001
            return False

    async def container_info(self, name: str) -> ContainerInfo | None:
        def run() -> ContainerInfo | None:
            import docker.errors

            try:
                return container_info_from_attrs(self.client.api.inspect_container(name))
            except docker.errors.NotFound:
                return None

        return await self._run(run)

    async def inspect(self, name: str) -> dict[str, Any]:
        return await self._run(lambda: self.client.api.inspect_container(name))

    async def list_containers(self, compose_project: str | None = None) -> list[ContainerInfo]:
        def run() -> list[ContainerInfo]:
            filters = {"label": f"{COMPOSE_PROJECT}={compose_project}"} if compose_project else {}
            out = []
            for c in self.client.containers.list(all=True, filters=filters):
                out.append(container_info_from_attrs(c.attrs))
            return out

        return await self._run(run)

    async def logs(
        self,
        name: str,
        tail: int = 200,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[str]:
        def run() -> list[str]:
            kwargs: dict[str, Any] = {"tail": tail, "timestamps": True}
            if since is not None:
                kwargs["since"] = since
            if until is not None:
                kwargs["until"] = until
            raw = self._get(name).logs(**kwargs)
            return raw.decode("utf-8", errors="replace").splitlines()

        return await self._run(run)

    async def stats(self, name: str) -> ContainerStats | None:
        def run() -> ContainerStats | None:
            container = self._get(name)
            if container.status != "running":
                return None
            return compute_stats(container.stats(stream=False))

        try:
            return await self._run(run)
        except Exception as exc:  # noqa: BLE001
            log.debug("stats for %s failed: %s", name, exc)
            return None

    async def events(
        self, since: datetime, until: datetime | None = None, containers: list[str] | None = None
    ) -> list[dict[str, Any]]:
        def run() -> list[dict[str, Any]]:
            filters: dict[str, Any] = {"type": "container"}
            if containers:
                filters["container"] = containers
            end = until or datetime.now(UTC)
            return list(
                self.client.events(
                    since=int(since.timestamp()),
                    until=int(end.timestamp()) + 1,
                    decode=True,
                    filters=filters,
                )
            )

        return await self._run(run)

    async def event_stream(self) -> AsyncIterator[dict[str, Any]]:  # type: ignore[override]
        """Live container events. Runs the blocking SDK stream in a thread."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | BaseException] = asyncio.Queue()
        stream = await self._run(
            lambda: self.client.events(decode=True, filters={"type": "container"})
        )

        def pump() -> None:
            try:
                for event in stream:
                    loop.call_soon_threadsafe(queue.put_nowait, event)
                loop.call_soon_threadsafe(queue.put_nowait, EOFError("docker event stream ended"))
            except BaseException as exc:  # noqa: BLE001
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, exc)

        thread = threading.Thread(target=pump, name="docker-events", daemon=True)
        thread.start()
        try:
            while True:
                item = await queue.get()
                if isinstance(item, BaseException):
                    raise DockerError(str(item))
                yield item
        finally:
            with contextlib.suppress(Exception):
                stream.close()

    async def images(self, repository: str) -> list[ImageInfo]:
        def run() -> list[ImageInfo]:
            out: list[ImageInfo] = []
            for image in self.client.images.list(name=repository):
                created = _parse_time(image.attrs.get("Created"))
                for tag in image.tags or []:
                    out.append(ImageInfo(tag=tag, id=image.id, created=created))
            out.sort(key=lambda i: i.created or datetime.min.replace(tzinfo=UTC), reverse=True)
            return out

        return await self._run(run)

    # ---- networks ----

    async def container_networks(self, container: str) -> list[str]:
        info = await self.container_info(container)
        return list(info.networks) if info else []

    async def connect_network(self, container: str, network: str) -> None:
        """Attach `container` to `network`. Idempotent: already attached is not an error."""

        def run() -> None:
            import docker.errors

            try:
                self.client.api.connect_container_to_network(container, network)
            except docker.errors.APIError as exc:
                text = str(exc).lower()
                if "already exists" in text or "already connected" in text:
                    return
                raise DockerError(f"cannot connect {container} to {network}: {exc}") from exc

        await self._run(run)

    async def disconnect_network(self, container: str, network: str) -> None:
        """Detach `container` from `network`. Idempotent: not attached is not an error."""

        def run() -> None:
            import docker.errors

            try:
                self.client.api.disconnect_container_from_network(container, network)
            except docker.errors.APIError as exc:
                text = str(exc).lower()
                if "is not connected" in text or "not connected" in text:
                    return
                raise DockerError(f"cannot disconnect {container} from {network}: {exc}") from exc

        await self._run(run)

    async def self_container_id(self) -> str | None:
        """AutoOps's own container name, or None when it does not run in a container.

        `AUTOOPS_SELF_CONTAINER` (or the `self_container` setting) wins; otherwise `$HOSTNAME`,
        which Docker sets to the short container id, is used when we are inside a container.
        """
        if self._self_id:
            return self._self_id
        explicit = self._self_hint or os.environ.get("AUTOOPS_SELF_CONTAINER") or ""
        candidate = explicit or os.environ.get("HOSTNAME", "")
        if not candidate or (not explicit and not Path("/.dockerenv").exists()):
            return None
        try:
            info = await self.container_info(candidate)
        except Exception as exc:  # noqa: BLE001
            log.debug("cannot inspect own container %s: %s", candidate, exc)
            return None
        if info is None:
            return None
        self._self_id = info.name
        return self._self_id

    # ---- actions ----

    async def restart(self, name: str, timeout: int = 10) -> None:
        await self._run(lambda: self._get(name).restart(timeout=timeout))

    async def start(self, name: str) -> None:
        await self._run(lambda: self._get(name).start())

    async def stop(self, name: str, timeout: int = 10) -> None:
        await self._run(lambda: self._get(name).stop(timeout=timeout))

    async def kill(self, name: str, signal: str = "SIGKILL") -> None:
        await self._run(lambda: self._get(name).kill(signal=signal))

    async def exec(self, name: str, cmd: list[str] | str) -> tuple[int, str]:
        def run() -> tuple[int, str]:
            result = self._get(name).exec_run(cmd, demux=False)
            output = (result.output or b"").decode("utf-8", errors="replace")
            return int(result.exit_code or 0), output

        return await self._run(run)

    async def recreate(
        self, name: str, image: str | None = None, env: dict[str, str] | None = None
    ) -> str:
        """Recreate a container with the same config, optionally a new image / extra env.

        On failure the original container is restored.
        """
        return await self._run(self._recreate_sync, name, image, env)

    def _create_like(
        self,
        attrs: dict[str, Any],
        name: str,
        image: str | None = None,
        env: dict[str, str] | None = None,
        extra_labels: dict[str, str] | None = None,
        keep_ports: bool = True,
        old_defaults: dict[str, Any] | None = None,
    ) -> str:
        api = self.client.api
        config = dict(attrs["Config"])
        host_config = dict(attrs["HostConfig"])
        if not keep_ports:
            host_config["PortBindings"] = {}
        if old_defaults:
            # A container's config merges its image's defaults (CMD, ENV, ...) with what the
            # user set. When swapping the image, keep only the user's part, so the NEW image's
            # CMD / ENTRYPOINT / ENV / HEALTHCHECK apply (a rebuilt image may change them).
            for key in ("Cmd", "Entrypoint", "WorkingDir", "User", "Healthcheck"):
                if config.get(key) == old_defaults.get(key):
                    config[key] = None
            old_env = set(old_defaults.get("Env") or [])
            config["Env"] = [e for e in (config.get("Env") or []) if e not in old_env]
        env_list = list(config.get("Env") or [])
        if env:
            current = dict(item.partition("=")[::2] for item in env_list)
            current.update(env)
            env_list = [f"{k}={v}" for k, v in current.items()]
        labels = {**(config.get("Labels") or {}), **(extra_labels or {})}
        networks = (attrs.get("NetworkSettings") or {}).get("Networks") or {}
        net_names = list(networks)
        networking_config = None
        if net_names:
            first = net_names[0]
            aliases = [a for a in (networks[first].get("Aliases") or []) if a]
            networking_config = {"EndpointsConfig": {first: {"Aliases": aliases or None}}}
        created = api.create_container(
            image=image or config["Image"],
            name=name,
            command=config.get("Cmd"),
            entrypoint=config.get("Entrypoint"),
            environment=env_list,
            labels=labels,
            working_dir=config.get("WorkingDir") or None,
            user=config.get("User") or None,
            hostname=None,
            healthcheck=config.get("Healthcheck"),
            host_config=host_config,
            networking_config=networking_config,
        )
        cid = created["Id"]
        for net in net_names[1:]:
            aliases = [a for a in (networks[net].get("Aliases") or []) if a]
            api.connect_container_to_network(cid, net, aliases=aliases or None)
        return cid

    def _recreate_sync(self, name: str, image: str | None, env: dict[str, str] | None) -> str:
        api = self.client.api
        if image:
            with contextlib.suppress(Exception):
                if not self.client.images.list(name=image):
                    self.client.images.pull(image)
        attrs = api.inspect_container(name)
        old_defaults: dict[str, Any] | None = None
        if image:
            with contextlib.suppress(Exception):
                old_defaults = api.inspect_image(attrs["Image"]).get("Config") or None
        backup = f"{name}-autoops-old-{int(time.time())}"
        api.stop(name, timeout=10)
        api.rename(name, backup)
        try:
            cid = self._create_like(attrs, name, image=image, env=env, old_defaults=old_defaults)
            api.start(cid)
        except Exception:
            with contextlib.suppress(Exception):
                api.remove_container(name, force=True)
            api.rename(backup, name)
            api.start(name)
            raise
        api.remove_container(backup, force=True)
        return cid

    async def build_image(
        self, context: bytes, tag: str, dockerfile: str, on_log: Callable[[str], None]
    ) -> str:
        """Build `tag` from a gzip tar build context (sent to the daemon, nothing is read from
        the host). Build output is streamed to `on_log` (called in the event-loop thread).
        Returns the image id. Raises DockerError on a failed build."""
        loop = asyncio.get_running_loop()

        def emit(line: str) -> None:
            loop.call_soon_threadsafe(on_log, line)

        def run() -> str:
            api = self.client.api
            stream = api.build(
                fileobj=io.BytesIO(context),
                custom_context=True,
                encoding="gzip",
                tag=tag,
                dockerfile=dockerfile,
                rm=True,
                forcerm=True,
                decode=True,
            )
            for chunk in stream:
                if chunk.get("error"):
                    raise DockerError(str(chunk["error"]).strip())
                text = chunk.get("stream") or chunk.get("status") or ""
                for line in str(text).splitlines():
                    if line.strip():
                        emit(line.rstrip())
            return str(api.inspect_image(tag)["Id"])

        try:
            return await self._run(run)
        except DockerError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DockerError(f"docker build failed: {exc}") from exc

    async def pull_image(self, ref: str, on_log: Callable[[str], None]) -> str:
        """Pull `ref` (repository[:tag]); progress is condensed to one line per layer state."""
        loop = asyncio.get_running_loop()

        def emit(line: str) -> None:
            loop.call_soon_threadsafe(on_log, line)

        def run() -> str:
            api = self.client.api
            repo, _, tag = ref.rpartition(":")
            if not repo or "/" in tag:  # no tag given (the colon belongs to a registry port)
                repo, tag = ref, "latest"
            seen: set[tuple[str, str]] = set()
            for chunk in api.pull(repo, tag=tag, stream=True, decode=True):
                if chunk.get("error"):
                    raise DockerError(str(chunk["error"]).strip())
                status, layer = str(chunk.get("status") or ""), str(chunk.get("id") or "")
                if status and (layer, status) not in seen and "Downloading" not in status:
                    seen.add((layer, status))
                    emit(f"{layer + ': ' if layer else ''}{status}")
            return str(api.inspect_image(f"{repo}:{tag}")["Id"])

        try:
            return await self._run(run)
        except DockerError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DockerError(f"docker pull failed: {exc}") from exc

    async def scale(self, name: str, replicas: int) -> list[str]:
        """Scale by cloning the service container (ports are not duplicated)."""

        def run() -> list[str]:
            api = self.client.api
            attrs = api.inspect_container(name)
            clones = [
                c
                for c in self.client.containers.list(
                    all=True, filters={"label": f"{SCALED_LABEL}={name}"}
                )
            ]
            want_clones = max(0, replicas - 1)
            names = [name]
            for clone in clones[want_clones:]:
                clone.remove(force=True)
            existing = {c.name for c in clones[:want_clones]}
            names.extend(sorted(existing))
            n = 2
            while len(names) < max(1, replicas):
                clone_name = f"{name}-{n}"
                n += 1
                if clone_name in existing:
                    continue
                cid = self._create_like(
                    attrs, clone_name, extra_labels={SCALED_LABEL: name}, keep_ports=False
                )
                api.start(cid)
                names.append(clone_name)
            if replicas == 0:
                api.stop(name, timeout=10)
                return []
            return names

        return await self._run(run)


class ExpectedDisruptions:
    """Containers AutoOps is acting on, so the events watcher ignores the resulting `die`s."""

    def __init__(self) -> None:
        self._until: dict[str, float] = {}

    def mark(self, container: str, seconds: float = 90.0) -> None:
        self._until[container.lstrip("/")] = time.monotonic() + seconds

    def is_expected(self, container: str) -> bool:
        until = self._until.get(container.lstrip("/"))
        return until is not None and until > time.monotonic()
