"""Test doubles for Docker, Prometheus, OpenAI and HTTP health endpoints."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx

from autoops.profiles import ProjectProfile
from autoops.tools.docker import ContainerInfo, ContainerStats, ImageInfo
from autoops.tools.prometheus import PrometheusTool


class FakeDocker:
    """In-memory Docker implementing the DockerAPI protocol."""

    def __init__(self) -> None:
        self.containers: dict[str, ContainerInfo] = {}
        self.logs_by_name: dict[str, list[str]] = {}
        self.calls: list[tuple[str, ...]] = []
        self.exec_handler: Callable[[str, list[str] | str], tuple[int, str]] | None = None
        self.on_action: Callable[[str, str], None] | None = None
        self.image_list: dict[str, list[ImageInfo]] = {}
        self.event_list: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.alive = True
        # timestamped log lines, served like `docker logs --timestamps --since`
        self.timed_logs: dict[str, list[tuple[datetime, str]]] = {}
        self.log_calls: list[tuple[str, datetime | None]] = []
        self.unreadable_logs: set[str] = set()
        # AutoOps's own container (None = not running in a container)
        self.self_container: str | None = None
        self.fail_network: str | None = None  # error message raised by connect/disconnect
        # deployments: build / pull / recreate
        self.built: dict[str, str] = {}  # tag -> image id of every image "built" so far
        self.build_error: str | None = None  # a failing build (the daemon's error text)
        self.build_lines: list[str] = ["Step 1/2 : FROM python:3.13", "Successfully built"]
        self.build_contexts: list[tuple[str, str, bytes]] = []  # (tag, dockerfile, tar.gz)
        self.pulled: list[str] = []
        self.pull_error: str | None = None
        self.bad_images: set[str] = set()  # images whose container comes up unhealthy

    @classmethod
    def for_profile(cls, profile: ProjectProfile) -> FakeDocker:
        fake = cls()
        for name, svc in profile.services.items():
            fake.add(
                svc.container,
                labels={
                    "com.docker.compose.project": profile.compose_project or profile.project,
                    "com.docker.compose.service": name,
                },
                image=f"{name}:latest",
                networks=[f"{profile.compose_project or profile.project}_default"],
            )
        return fake

    def add(self, name: str, state: str = "running", **kwargs: Any) -> ContainerInfo:
        info = ContainerInfo(
            name=name,
            id=f"id-{name}",
            state=state,
            started_at=datetime.now(UTC) - timedelta(hours=1),
            created_at=datetime.now(UTC) - timedelta(days=1),
            **kwargs,
        )
        self.containers[name] = info
        return info

    def _need(self, name: str) -> ContainerInfo:
        if name not in self.containers:
            raise RuntimeError(f"container '{name}' not found")
        return self.containers[name]

    def _act(self, action: str, name: str) -> None:
        self.calls.append((action, name))
        if self.on_action:
            self.on_action(action, name)

    async def ping(self) -> bool:
        return self.alive

    async def container_info(self, name: str) -> ContainerInfo | None:
        return self.containers.get(name)

    async def list_containers(self, compose_project: str | None = None) -> list[ContainerInfo]:
        return [
            c
            for c in self.containers.values()
            if compose_project is None or c.compose_project == compose_project
        ]

    def add_log(self, name: str, line: str, at: datetime | None = None, count: int = 1) -> None:
        """Append timestamped log line(s); `logs(since=...)` filters on them like Docker."""
        when = at or datetime.now(UTC)
        entries = self.timed_logs.setdefault(name, [])
        for i in range(count):
            entries.append((when + timedelta(microseconds=len(entries) + i), line))

    async def logs(
        self,
        name: str,
        tail: int = 200,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[str]:
        self._need(name)
        self.log_calls.append((name, since))
        if name in self.unreadable_logs:
            raise RuntimeError(f"cannot read logs of {name}")
        lines = list(self.logs_by_name.get(name, []))
        floor = int(since.timestamp()) if since is not None else None  # Docker: whole seconds
        for ts, line in self.timed_logs.get(name, []):
            if floor is None or ts.timestamp() >= floor:
                lines.append(f"{ts.astimezone(UTC):%Y-%m-%dT%H:%M:%S.%f}000Z {line}")
        return lines[-tail:]

    async def stats(self, name: str) -> ContainerStats | None:
        if name not in self.containers or self.containers[name].state != "running":
            return None
        return ContainerStats(cpu_percent=1.5, memory_bytes=50_000_000, memory_limit_bytes=None)

    async def events(
        self, since: datetime, until: datetime | None = None, containers: list[str] | None = None
    ) -> list[dict[str, Any]]:
        return list(self.event_list)

    async def event_stream(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            yield await self._queue.get()

    def emit(self, event: dict[str, Any]) -> None:
        self._queue.put_nowait(event)

    async def restart(self, name: str, timeout: int = 10) -> None:
        info = self._need(name)
        info.state, info.health = "running", "healthy" if info.health != "none" else "none"
        info.restart_count += 1
        info.started_at = datetime.now(UTC)
        self._act("restart", name)

    async def start(self, name: str) -> None:
        self._need(name).state = "running"
        self._act("start", name)

    async def stop(self, name: str, timeout: int = 10) -> None:
        self._need(name).state = "exited"
        self._act("stop", name)

    async def kill(self, name: str, signal: str = "SIGKILL") -> None:
        info = self._need(name)
        info.state, info.exit_code = "exited", 137
        self._act("kill", name)

    async def exec(self, name: str, cmd: list[str] | str) -> tuple[int, str]:
        self._need(name)
        self.calls.append(("exec", name, json.dumps(cmd)))
        if self.exec_handler:
            return self.exec_handler(name, cmd)
        return 0, "OK\n"

    async def build_image(self, context: bytes, tag: str, dockerfile: str, on_log: Any) -> str:
        self.calls.append(("build", tag, dockerfile))
        self.build_contexts.append((tag, dockerfile, context))
        for line in self.build_lines:
            on_log(line)
        if self.build_error:
            from autoops.tools.docker import DockerError

            raise DockerError(self.build_error)
        image_id = f"sha256:built{len(self.built) + 1}"
        self.built[tag] = image_id
        return image_id

    async def pull_image(self, ref: str, on_log: Any) -> str:
        self.calls.append(("pull", ref))
        if self.pull_error:
            from autoops.tools.docker import DockerError

            raise DockerError(self.pull_error)
        on_log(f"Pulling {ref}")
        self.pulled.append(ref)
        self.built[ref] = f"sha256:pulled{len(self.pulled)}"
        return self.built[ref]

    async def recreate(
        self, name: str, image: str | None = None, env: dict[str, str] | None = None
    ) -> str:
        info = self._need(name)
        if image:
            info.image = image
            info.image_id = self.built.get(image) or (
                image if image.startswith("sha256:") else f"sha256:{image}"
            )
            info.created_at = datetime.now(UTC)
            info.started_at = datetime.now(UTC)
            bad = image in self.bad_images or info.image_id in self.bad_images
            info.health = (
                "unhealthy" if bad else ("none" if info.health == "unhealthy" else info.health)
            )
        if env:
            info.env.update(env)
        info.state = "running"
        self._act("recreate", name)
        return info.id

    async def scale(self, name: str, replicas: int) -> list[str]:
        self._act("scale", name)
        return [name] + [f"{name}-{i}" for i in range(2, replicas + 1)]

    async def images(self, repository: str) -> list[ImageInfo]:
        return self.image_list.get(repository, [])

    # ---- networks ----

    async def container_networks(self, container: str) -> list[str]:
        info = self.containers.get(container)
        return list(info.networks) if info else []

    async def connect_network(self, container: str, network: str) -> None:
        info = self._need(container)
        if self.fail_network:
            raise RuntimeError(self.fail_network)
        self.calls.append(("connect_network", container, network))
        if network not in info.networks:
            info.networks.append(network)

    async def disconnect_network(self, container: str, network: str) -> None:
        info = self._need(container)
        if self.fail_network:
            raise RuntimeError(self.fail_network)
        self.calls.append(("disconnect_network", container, network))
        if network in info.networks:
            info.networks.remove(network)

    async def self_container_id(self) -> str | None:
        return self.self_container if self.self_container in self.containers else None

    def add_self(self, name: str = "autoops", networks: list[str] | None = None) -> ContainerInfo:
        """Register AutoOps's own container."""
        self.self_container = name
        return self.add(name, networks=list(networks or ["autoops-net"]))


def prom_vector(value: float | None, labels: dict[str, str] | None = None) -> dict[str, Any]:
    result = (
        [] if value is None else [{"metric": labels or {}, "value": [1_700_000_000, str(value)]}]
    )
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


class FakePrometheus:
    """Builds a PrometheusTool backed by an httpx MockTransport.

    `values` maps a substring of the PromQL query to the value returned (None = empty).
    Unmatched queries return an empty result. `firing` is the set of firing alert names.
    """

    def __init__(self) -> None:
        self.values: dict[str, float | None] = {}
        self.firing: set[str] = set()
        self.ready = True
        self.queries: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/-/ready":
            return httpx.Response(200 if self.ready else 503, text="ready")
        query = request.url.params.get("query", "")
        self.queries.append(query)
        if query.startswith("ALERTS"):
            name = query.split('alertname="', 1)[1].split('"', 1)[0]
            return httpx.Response(200, json=prom_vector(1 if name in self.firing else None))
        value = next((v for k, v in self.values.items() if k in query), None)
        if request.url.path.endswith("query_range"):
            result = (
                []
                if value is None
                else [
                    {
                        "metric": {},
                        "values": [[1_700_000_000 + 15 * i, str(value)] for i in range(5)],
                    }
                ]
            )
            return httpx.Response(
                200, json={"status": "success", "data": {"resultType": "matrix", "result": result}}
            )
        return httpx.Response(200, json=prom_vector(value))

    def tool(self) -> PrometheusTool:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return PrometheusTool("http://prometheus:9090", client)


class FakeHTTP:
    """Mock for outbound HTTP (health endpoints, Slack, GitHub, chaos load)."""

    def __init__(self) -> None:
        self.health: dict[str, tuple[int, str]] = {}
        self.requests: list[httpx.Request] = []
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        for prefix, fn in self.routes.items():
            if url.startswith(prefix):
                return fn(request)
        if url in self.health:
            code, body = self.health[url]
            return httpx.Response(code, text=body)
        return httpx.Response(200, json={"status": "ok"})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


class FakeOpenAI:
    """Mimics the subset of AsyncOpenAI used by AutoOps."""

    def __init__(self, responder: Callable[[type, str], Any] | None = None, fail: bool = False):
        self.responder = responder
        self.fail = fail
        self.calls: list[dict[str, Any]] = []
        self.responses = SimpleNamespace(parse=self._parse, create=self._create)
        self.embeddings = SimpleNamespace(create=self._embed)
        self.models = SimpleNamespace(list=self._models)

    async def _parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("upstream error")
        schema = kwargs["text_format"]
        value = self.responder(schema, kwargs["input"]) if self.responder else None
        return SimpleNamespace(
            output_parsed=value, model=kwargs["model"], usage=SimpleNamespace(total_tokens=42)
        )

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("upstream error")
        return SimpleNamespace(output_text="OK")

    async def _embed(self, model: str, input: list[str]) -> Any:  # noqa: A002
        from autoops.llm.embeddings import HashEmbedder

        vectors = await HashEmbedder(1536).embed(list(input))
        return SimpleNamespace(
            data=[SimpleNamespace(index=i, embedding=v) for i, v in enumerate(vectors)]
        )

    async def _models(self) -> Any:
        return SimpleNamespace(
            data=[SimpleNamespace(id="gpt-6-luna"), SimpleNamespace(id="gpt-6-sol")]
        )


class FakeAnthropic:
    """Mimics the subset of AsyncAnthropic used by AutoOps (messages.parse / create / models)."""

    def __init__(
        self,
        responder: Callable[[type, str], Any] | None = None,
        error: Exception | None = None,
        models: list[str] | None = None,
        stop_reason: str = "end_turn",
    ):
        self.responder = responder
        self.error = error
        self.stop_reason = stop_reason
        self.calls: list[dict[str, Any]] = []
        self._models = models or ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
        self.messages = SimpleNamespace(parse=self._parse, create=self._create)
        self.models = SimpleNamespace(list=self._list)

    async def _parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        schema = kwargs["output_format"]
        user = kwargs["messages"][0]["content"]
        value = self.responder(schema, user) if self.responder else None
        return SimpleNamespace(
            parsed_output=value,
            stop_reason=self.stop_reason,
            stop_details=SimpleNamespace(category="cyber"),
            model=kwargs["model"],
            usage=SimpleNamespace(input_tokens=30, output_tokens=12),
        )

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="OK")])

    def _list(self, **kwargs: Any) -> Any:
        ids = self._models

        async def gen() -> Any:
            for i in ids:
                yield SimpleNamespace(id=i)

        return gen()


class FakeGemini:
    """Mimics the subset of google.genai.Client used by AutoOps (client.aio.models.*)."""

    def __init__(
        self,
        responder: Callable[[type, str], Any] | None = None,
        error: Exception | None = None,
        models: list[str] | None = None,
        dim: int = 8,
    ):
        self.responder = responder
        self.error = error
        self.dim = dim
        self.calls: list[dict[str, Any]] = []
        self._models = models or ["gemini-3.8-flash", "gemini-3.1-pro-preview"]
        self.aio = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=self._generate, embed_content=self._embed, list=self._list
            )
        )

    async def _generate(self, model: str, contents: str, config: Any = None) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.error:
            raise self.error
        schema = getattr(config, "response_schema", None)
        value = self.responder(schema, contents) if self.responder and schema else None
        return SimpleNamespace(
            parsed=value,
            text=value.model_dump_json() if value is not None else "OK",
            usage_metadata=SimpleNamespace(total_token_count=55),
            model_version=model,
        )

    async def _embed(self, model: str, contents: list[str]) -> Any:
        self.calls.append({"model": model, "contents": contents, "embed": True})
        if self.error:
            raise self.error
        from autoops.llm.embeddings import HashEmbedder

        vectors = await HashEmbedder(self.dim).embed(list(contents))
        return SimpleNamespace(embeddings=[SimpleNamespace(values=v) for v in vectors])

    async def _list(self) -> Any:
        names = self._models

        async def gen() -> Any:
            for n in names:
                yield SimpleNamespace(
                    name=f"models/{n}", supported_actions=["generateContent", "countTokens"]
                )

        return gen()
