"""Text embeddings: OpenAI when a key is configured, otherwise a deterministic local
hashed bag-of-words so the knowledge base works fully offline."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Protocol

_TOKEN = re.compile(r"[a-z0-9_]+")
_STOP = frozenset(
    "a an the and or of to in on for is are was were be been it this that with as at by from "
    "not no but if then so than into over under after before".split()
)
OPENAI_DIMS = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}


class Embedder(Protocol):
    name: str
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


def tokenize(text: str) -> list[str]:
    return [w for w in _TOKEN.findall(text.lower()) if w not in _STOP and len(w) > 1]


def _camel_split(text: str) -> str:
    """RedisMemoryHigh -> 'Redis Memory High', so alert names match prose."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)


class HashEmbedder:
    """Signed feature hashing of unigrams + bigrams, L2-normalized. Deterministic."""

    def __init__(self, dim: int = 512):
        self.dim = dim
        self.name = f"hash{dim}"

    def embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = tokenize(text + " " + _camel_split(text))
        features = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:], strict=False)]
        for feat in features:
            digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
            h = int.from_bytes(digest, "big")
            idx = h % self.dim
            sign = 1.0 if (h >> 63) & 1 else -1.0
            vec[idx] += sign * (0.5 if "_" in feat and feat.count("_") == 1 else 1.0)
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]


class OpenAIEmbedder:
    provider = "openai"

    def __init__(self, client: Any, model: str):
        self._client = client
        self.model = model
        self.name = model
        self.dim = OPENAI_DIMS.get(model, 0)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        response = await self._client.embeddings.create(model=self.model, input=texts)
        vectors = [d.embedding for d in sorted(response.data, key=lambda d: d.index)]
        if vectors and not self.dim:
            self.dim = len(vectors[0])
        return vectors


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
