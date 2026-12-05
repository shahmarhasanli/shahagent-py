"""Reranking of search candidates with the Voyage AI rerank API (same key as embeddings).

A cross-encoder reads the query and each candidate together, so it judges relevance far better
than vector distance or keyword rank alone. Its score also tells "relevant" from "nothing
relevant": candidates below KNOWLEDGE_RERANK_MIN_SCORE are dropped, so the agent hears that the
knowledge base has no answer instead of getting loosely related text.

`get_reranker()` returns None without VOYAGE_API_KEY or with KNOWLEDGE_RERANK_ENABLED=false; search
then ranks by reciprocal rank fusion. Tests replace `get_reranker` with a fake.
"""

from typing import Protocol

import httpx

from app.config import get_settings

VOYAGE_RERANK_URL = "https://api.voyageai.com/v1/rerank"


class Reranker(Protocol):
    model: str
    tokens_used: int  # running total reported by the provider, for AI usage

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        """A relevance score per document, in input order (roughly 0 to 1, higher is better)."""
        ...


class VoyageReranker:
    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model
        self.tokens_used = 0

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                VOYAGE_RERANK_URL,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"query": query, "documents": documents, "model": self.model, "truncation": True},
            )
            r.raise_for_status()
        body = r.json()
        self.tokens_used += int(body.get("usage", {}).get("total_tokens", 0))
        scores = [0.0] * len(documents)
        for item in body["data"]:
            scores[item["index"]] = float(item["relevance_score"])
        return scores


def get_reranker() -> Reranker | None:
    s = get_settings()
    if not s.voyage_api_key or not s.knowledge_rerank_enabled:
        return None
    return VoyageReranker(s.voyage_api_key, s.knowledge_rerank_model)
