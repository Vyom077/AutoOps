from __future__ import annotations

from pathlib import Path

from autoops.knowledge.markdown import parse_postmortem_file, render_markdown, split_frontmatter
from autoops.llm.embeddings import HashEmbedder, cosine
from tests.conftest import SEED_REDIS


def test_parse_seed(tmp_path: Path):
    f = tmp_path / "redis-oom.md"
    f.write_text(SEED_REDIS)
    pm = parse_postmortem_file(f)
    assert pm.title == "Redis OOM took down the product cache"
    assert (pm.project, pm.service, pm.category) == ("demo-target", "redis", "resource_exhaustion")
    assert pm.tags == ["redis", "oom", "maxmemory"]
    assert "OOM command not allowed" in pm.symptoms
    assert pm.root_cause.startswith("Redis hit maxmemory")
    assert pm.resolution.startswith("Flushed")
    assert parse_postmortem_file(f).id == pm.id  # stable id -> idempotent


def test_parse_without_frontmatter(tmp_path: Path):
    f = tmp_path / "x.md"
    f.write_text("# Some outage\n\n## Root cause\nbad\n")
    pm = parse_postmortem_file(f)
    assert pm.title == "Some outage" and pm.category == "unknown" and pm.root_cause == "bad"
    assert split_frontmatter("no front")[0] == {}


def test_render_roundtrip(tmp_path: Path):
    md = render_markdown("T", "s", "r", "f", category="crash", tags=["a"], timeline=["t1"])
    f = tmp_path / "t.md"
    f.write_text(md)
    pm = parse_postmortem_file(f)
    assert (pm.title, pm.symptoms, pm.root_cause, pm.resolution) == ("T", "s", "r", "f")


def test_hash_embedder_is_deterministic_and_semantic():
    e = HashEmbedder(256)
    a = e.embed_one("RedisMemoryHigh redis out of memory")
    assert a == e.embed_one("RedisMemoryHigh redis out of memory")
    redis = e.embed_one("redis maxmemory OOM command not allowed")
    pg = e.embed_one("postgres too many clients connections")
    assert cosine(a, redis) > cosine(a, pg)


async def test_seed_ingest_is_idempotent(harness, knowledge_dir):
    kb = harness.services.knowledge
    assert await kb.count() == 2
    assert await kb.ingest_dir(knowledge_dir) == 0
    (knowledge_dir / "pg-conn.md").write_text(
        (knowledge_dir / "pg-conn.md").read_text().replace("Leaked", "Many leaked")
    )
    assert await kb.ingest_dir(knowledge_dir) == 1
    assert await kb.count() == 2
    assert await kb.ingest_dir(knowledge_dir / "missing") == 0


async def test_postmortem_endpoints(client):
    seeds = (await client.get("/postmortems")).json()
    assert {p["source"] for p in seeds} == {"seed"}
    r = await client.post(
        "/postmortems",
        json={
            "title": "Qdrant crashed",
            "project": "demo-target",
            "service": "qdrant",
            "category": "crash",
            "symptoms": "search 502",
            "root_cause": "qdrant segfault",
            "resolution": "restart qdrant",
            "tags": ["qdrant"],
        },
    )
    assert r.status_code == 201, r.text
    pm = r.json()
    assert pm["source"] == "manual" and "## Resolution" in pm["markdown"]
    matches = (await client.post("/postmortems/search", json={"query": "qdrant crashed"})).json()
    assert matches[0]["postmortem_id"] == pm["id"]
    assert set(matches[0]) == {"postmortem_id", "title", "score"}
    found = (await client.get("/postmortems", params={"q": "too many clients"})).json()
    assert found[0]["title"] == "Postgres connection exhaustion"
    assert (await client.get(f"/postmortems/{pm['id']}")).json()["title"] == "Qdrant crashed"
    assert (
        await client.post("/postmortems", json={"title": "x", "category": "bogus"})
    ).status_code == 422
    assert (await client.delete(f"/postmortems/{pm['id']}")).status_code == 204
    assert (await client.get(f"/postmortems/{pm['id']}")).status_code == 404
    assert (await client.delete(f"/postmortems/{pm['id']}")).status_code == 404
    matches = (await client.post("/postmortems/search", json={"query": "qdrant crashed"})).json()
    assert pm["id"] not in [m["postmortem_id"] for m in matches]


async def test_search_falls_back_when_qdrant_fails(harness):
    kb = harness.services.knowledge

    async def broken(*_a, **_k):
        raise RuntimeError("qdrant down")

    kb.qdrant.query_points = broken  # type: ignore[method-assign]
    matches = await kb.search("redis maxmemory OOM")
    assert matches[0].title == "Redis OOM took down the product cache"


async def test_switching_to_openai_reindexes(harness):
    from tests.fakes import FakeOpenAI

    h = harness
    h.services.llm._factory = lambda *_a: FakeOpenAI()
    await h.client.put("/settings", json={"llm": {"api_key": "sk-x"}})
    kb = h.services.knowledge
    name = kb.collection_for(kb.embedder)
    assert name == "postmortems__openai-text-embedding-3-small"
    assert (await kb.qdrant.count(name)).count == 2


async def test_collection_name_includes_the_provider(harness):
    from autoops.llm.embeddings import HashEmbedder, OpenAIEmbedder

    kb = harness.services.knowledge
    assert kb.collection_for(HashEmbedder()) == "postmortems__hash512"
    emb = OpenAIEmbedder(object(), "text-embedding-3-small")
    assert kb.collection_for(emb) == "postmortems__off-text-embedding-3-small"
    r = await harness.client.put(
        "/settings", json={"llm": {"mode": "local", "base_url": "http://llm.local/v1"}}
    )
    assert r.status_code == 200, r.text
    assert kb.collection_for(emb) == "postmortems__local-text-embedding-3-small"
    await harness.client.put("/settings", json={"llm": {"mode": "off"}})
    assert kb.collection_for(emb).startswith("postmortems__off-")
    # switching the mode re-indexed every postmortem into the provider's own collection
    await harness.client.put(
        "/settings", json={"llm": {"mode": "local", "base_url": "http://x/v1"}}
    )
    name = kb.collection_for(kb.embedder)
    assert name.startswith("postmortems__") and (await kb.qdrant.count(name)).count == 2
