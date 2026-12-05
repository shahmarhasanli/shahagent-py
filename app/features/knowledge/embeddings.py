"""Text embeddings for semantic knowledge search, using the Voyage AI API.

Anthropic has no embeddings endpoint and recommends Voyage. `get_embedder()` returns None when
VOYAGE_API_KEY is not set; search then falls back to keyword-only. Tests replace `get_embedder`
with a fake, like they do for Claude.
"""

import logging
from typing import Literal, Protocol

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

VOYAGE_URL = "https://api.voyageai.com/v1/embeddings"
_BATCH = 128  # Voyage accepts up to 1000 inputs per call; smaller batches stay under the token cap.

InputType = Literal["document", "query"]


class Embedder(Protocol):
    async def embed(self, texts: list[str], input_type: InputType) -> list[list[float]]: ...


class VoyageEmbedder:
    def __init__(self, api_key: str, model: str, dimensions: int):
        self.api_key, self.model, self.dimensions = api_key, model, dimensions

    async def embed(self, texts: list[str], input_type: InputType) -> list[list[float]]:
        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=30) as client:
            for start in range(0, len(texts), _BATCH):
                r = await client.post(
                    VOYAGE_URL,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "input": texts[start : start + _BATCH],
                        "model": self.model,
                        "input_type": input_type,
                        "output_dimension": self.dimensions,
                    },
                )
                r.raise_for_status()
                data = sorted(r.json()["data"], key=lambda d: d["index"])
                vectors.extend(d["embedding"] for d in data)
        return vectors


def get_embedder() -> Embedder | None:
    s = get_settings()
    if not s.voyage_api_key:
        return None
    return VoyageEmbedder(s.voyage_api_key, s.embedding_model, s.embedding_dimensions)


async def embed_or_none(texts: list[str], input_type: InputType) -> list[list[float]] | None:
    """Embeddings for `texts`, or None if no provider is set up or the call fails (callers degrade)."""
    embedder = get_embedder()
    if embedder is None or not texts:
        return None
    try:
        return await embedder.embed(texts, input_type)
    except (httpx.HTTPError, KeyError, ValueError):
        log.warning("Embedding %d text(s) failed; using keyword search only", len(texts), exc_info=True)
        return None
