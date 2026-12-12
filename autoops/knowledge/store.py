"""Postmortem knowledge base: Postgres is the source of truth, Qdrant the vector index.

The Qdrant collection name includes the embedder (``postmortems__hash512`` offline,
``postmortems__text-embedding-3-small`` with OpenAI), so switching between offline and
OpenAI never mixes vector sizes; a fresh collection is rebuilt from the database.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import func, select

from autoops.db import Database, Postmortem
from autoops.events import EventBus
from autoops.knowledge.markdown import normalize_category, parse_postmortem_file, render_markdown
from autoops.llm.client import LLM
from autoops.llm.embeddings import Embedder, HashEmbedder, cosine
from autoops.schemas import Postmortem as PostmortemOut
from autoops.schemas import PostmortemIn, PostmortemMatch

log = logging.getLogger(__name__)
MIN_SCORE = 0.05  # matches below this are noise


def embedding_text(pm: Postmortem) -> str:
    return "\n".join(
        part
        for part in [
            pm.title,
            f"category: {pm.category}",
            f"service: {pm.service}" if pm.service else "",
            " ".join(str(t) for t in (pm.tags or [])),
            pm.symptoms,
            pm.root_cause,
            pm.resolution,
        ]
        if part
    )


class KnowledgeBase:
    def __init__(
        self,
        db: Database,
        qdrant: AsyncQdrantClient,
        llm: LLM,
        bus: EventBus,
        collection_base: str = "postmortems",
        embed_model: Callable[[], str] | None = None,
    ):
        self.db = db
        self.qdrant = qdrant
        self.llm = llm
        self.bus = bus
        self.collection_base = collection_base
        self._embed_model = embed_model or (lambda: "text-embedding-3-small")
        self._offline = HashEmbedder()
        self._ready_collection: str | None = None

    # ---- embedder / collection ----

    @property
    def embedder(self) -> Embedder:
        # the embeddings provider and model come from the settings (OpenAI, Gemini, or the local
        # hashing embedder when none can embed, e.g. Anthropic has no embeddings API)
        return self.llm.make_embedder() or self._offline

    def collection_for(self, embedder: Embedder) -> str:
        name = embedder.name
        if not isinstance(embedder, HashEmbedder):
            # the provider is part of the name: a local server and OpenAI may serve the same
            # model name with different vector sizes, so they never share a collection
            provider = getattr(embedder, "provider", "openai")
            name = f"{self.llm.mode if provider == 'openai' else provider}-{name}"
        suffix = re.sub(r"[^a-zA-Z0-9_-]+", "-", name)
        return f"{self.collection_base}__{suffix}"

    async def qdrant_ok(self) -> bool:
        try:
            await self.qdrant.get_collections()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def _ensure_collection(self, embedder: Embedder) -> str:
        name = self.collection_for(embedder)
        if self._ready_collection == name:
            return name
        if await self.qdrant.collection_exists(name):
            size = await self._collection_size(name)
            dim = embedder.dim or len((await embedder.embed(["probe"]))[0])
            if size and dim and size != dim:
                # the same provider + model name now yields another vector size (a local server
                # swapped its model, an alias moved): never mix sizes, use a sized collection
                name = f"{name}-d{dim}"
                log.info("embedding size changed (%d -> %d); using collection %s", size, dim, name)
        if not await self.qdrant.collection_exists(name):
            dim = embedder.dim or len((await embedder.embed(["probe"]))[0])
            await self.qdrant.create_collection(
                name, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE)
            )
            log.info("created qdrant collection %s (dim %d)", name, dim)
        self._ready_collection = name
        return name

    async def _collection_size(self, name: str) -> int:
        try:
            info = await self.qdrant.get_collection(name)
            vectors = info.config.params.vectors
            return int(getattr(vectors, "size", 0) or 0)
        except Exception:  # noqa: BLE001
            return 0

    async def sync_index(self) -> int:
        """Make sure every stored postmortem is in the current collection. Returns #indexed."""
        embedder = self.embedder
        name = await self._ensure_collection(embedder)
        async with self.db.session() as session:
            rows = list((await session.execute(select(Postmortem))).scalars())
        indexed = (await self.qdrant.count(name, exact=True)).count
        if indexed >= len(rows):
            return 0
        if rows:
            await self._upsert(rows, embedder, name)
        log.info("indexed %d postmortem(s) into %s", len(rows), name)
        return len(rows)

    async def _upsert(self, rows: list[Postmortem], embedder: Embedder, name: str) -> None:
        vectors = await embedder.embed([embedding_text(r) for r in rows])
        await self.qdrant.upsert(
            name,
            points=[
                models.PointStruct(
                    id=r.id,
                    vector=v,
                    payload={"title": r.title, "project": r.project, "category": r.category},
                )
                for r, v in zip(rows, vectors, strict=True)
            ],
        )

    async def index(self, row: Postmortem) -> bool:
        try:
            embedder = self.embedder
            name = await self._ensure_collection(embedder)
            await self._upsert([row], embedder, name)
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("indexing postmortem %s failed: %s", row.id, exc)
            return False

    async def unindex(self, postmortem_id: str) -> None:
        try:
            name = await self._ensure_collection(self.embedder)
            await self.qdrant.delete(
                name, points_selector=models.PointIdsList(points=[postmortem_id])
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("removing postmortem %s from qdrant failed: %s", postmortem_id, exc)

    async def on_settings_change(self, changed: set[str]) -> None:
        if changed & {
            "openai_api_key",
            "anthropic_api_key",
            "gemini_api_key",
            "embed_provider",
            "gemini_base_url",
            "embed_model",
            "llm_mode",
            "llm_base_url",
            "llm_api",
        }:
            self._ready_collection = None
            try:
                await self.sync_index()
            except Exception as exc:  # noqa: BLE001
                log.warning("re-indexing postmortems failed: %s", exc)

    # ---- search ----

    async def search(
        self, query: str, limit: int = 5, project: str | None = None
    ) -> list[PostmortemMatch]:
        if not query.strip():
            return []
        try:
            embedder = self.embedder
            name = await self._ensure_collection(embedder)
            [vector] = await embedder.embed([query])
            flt = None
            if project:
                flt = models.Filter(
                    should=[
                        models.FieldCondition(
                            key="project", match=models.MatchValue(value=project)
                        ),
                        models.IsNullCondition(is_null=models.PayloadField(key="project")),
                    ]
                )
            result = await self.qdrant.query_points(
                name, query=vector, limit=limit, query_filter=flt, with_payload=True
            )
            return [
                PostmortemMatch(
                    postmortem_id=str(p.id),
                    title=str((p.payload or {}).get("title", "")),
                    score=round(float(p.score), 4),
                )
                for p in result.points
                if p.score >= MIN_SCORE
            ]
        except Exception as exc:  # noqa: BLE001
            log.warning("vector search failed (%s); using local lexical search", exc)
            return await self._local_search(query, limit, project)

    async def _local_search(
        self, query: str, limit: int, project: str | None
    ) -> list[PostmortemMatch]:
        async with self.db.session() as session:
            stmt = select(Postmortem)
            if project:
                stmt = stmt.where((Postmortem.project == project) | Postmortem.project.is_(None))
            rows = list((await session.execute(stmt)).scalars())
        [qv] = await self._offline.embed([query])
        scored = sorted(
            ((cosine(qv, self._offline.embed_one(embedding_text(r))), r) for r in rows),
            key=lambda x: x[0],
            reverse=True,
        )
        return [
            PostmortemMatch(postmortem_id=r.id, title=r.title, score=round(s, 4))
            for s, r in scored[:limit]
            if s >= MIN_SCORE
        ]

    # ---- CRUD ----

    async def create(
        self,
        data: PostmortemIn,
        source: str = "manual",
        incident_id: str | None = None,
        markdown_extra: dict[str, Any] | None = None,
    ) -> Postmortem:
        markdown = data.markdown or render_markdown(
            data.title,
            data.symptoms,
            data.root_cause,
            data.resolution,
            project=data.project,
            service=data.service,
            category=data.category,
            tags=data.tags,
            **(markdown_extra or {}),
        )
        row = Postmortem(
            title=data.title,
            project=data.project,
            service=data.service,
            incident_id=incident_id,
            category=data.category,
            symptoms=data.symptoms,
            root_cause=data.root_cause,
            resolution=data.resolution,
            markdown=markdown,
            tags=list(data.tags),
            source=source,
        )
        async with self.db.session() as session:
            session.add(row)
            await session.commit()
        await self.index(row)
        self.bus.publish("postmortem.created", PostmortemOut.of(row))
        return row

    async def delete(self, postmortem_id: str) -> bool:
        async with self.db.session() as session:
            row = await session.get(Postmortem, postmortem_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
        await self.unindex(postmortem_id)
        return True

    async def count(self) -> int:
        async with self.db.session() as session:
            return int((await session.execute(select(func.count(Postmortem.id)))).scalar_one())

    async def ingest_dir(self, directory: Path) -> int:
        """Idempotently import seed postmortems (``*.md``). Returns #created or updated."""
        if not directory.is_dir():
            log.info("no seed postmortems at %s", directory)
            return 0
        changed: list[Postmortem] = []
        async with self.db.session() as session:
            for file in sorted(directory.rglob("*.md")):
                try:
                    parsed = parse_postmortem_file(file)
                except Exception as exc:  # noqa: BLE001
                    log.error("cannot parse postmortem %s: %s", file, exc)
                    continue
                row = await session.get(Postmortem, parsed.id)
                if row is not None and row.content_hash == parsed.content_hash:
                    continue
                if row is None:
                    row = Postmortem(id=parsed.id, source="seed")
                    session.add(row)
                row.title = parsed.title
                row.project = parsed.project
                row.service = parsed.service
                row.category = normalize_category(parsed.category)
                row.tags = parsed.tags
                row.symptoms = parsed.symptoms
                row.root_cause = parsed.root_cause
                row.resolution = parsed.resolution
                row.markdown = parsed.markdown
                row.content_hash = parsed.content_hash
                changed.append(row)
            await session.commit()
        for row in changed:
            await self.index(row)
        if changed:
            log.info("ingested %d seed postmortem(s) from %s", len(changed), directory)
        return len(changed)
