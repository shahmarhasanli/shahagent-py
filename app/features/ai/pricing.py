"""What AI calls cost in USD, from the prices in `AI_MODEL_PRICES`.

Prices are configured, not built in, because providers change them. The setting is JSON keyed by
"provider:model", in USD per million tokens:

    {"anthropic:claude-opus-5-5": {"input": 5, "output": 25, "cache_read": 0.5, "cache_write": 6.25},
     "voyage:voyage-4": {"input": 0.06}}

`cache_read` and `cache_write` are optional: without them, the provider's cache weights
(llm.CacheWeights) are applied to the input price. A model with no price has no cost (None), and
the usage endpoint lists it so staff know the cost figures are incomplete.
"""

from decimal import Decimal

from app.config import get_settings
from app.features.ai import llm

PER_TOKEN = Decimal(1_000_000)
PLACES = Decimal("0.000001")


def price_of(provider: str | None, model: str) -> dict[str, float] | None:
    return get_settings().ai_model_prices.get(f"{provider}:{model}") if provider else None


def is_priced(provider: str | None, model: str) -> bool:
    return price_of(provider, model) is not None


def cost_usd(
    provider: str | None, model: str, usage: llm.TokenUsage, *, batch: bool = False, cache_ttl: str = "5m"
) -> Decimal | None:
    price = price_of(provider, model)
    if price is None:
        return None
    profile = llm.PROFILES.get(provider or "")
    weights = profile.cache_weights if profile else llm.CacheWeights()
    p_in = Decimal(str(price.get("input", 0)))
    p_out = Decimal(str(price.get("output", 0)))
    p_read = Decimal(str(price["cache_read"])) if "cache_read" in price else p_in * Decimal(str(weights.read))
    write_weight = weights.write_1h if cache_ttl == "1h" else weights.write_5m
    p_write = Decimal(str(price["cache_write"])) if "cache_write" in price else p_in * Decimal(str(write_weight))
    total = usage.input * p_in + usage.output * p_out + usage.cache_read * p_read + usage.cache_write * p_write
    if batch:
        total /= 2
    return (total / PER_TOKEN).quantize(PLACES)


def embedding_cost_usd(model: str, tokens: int) -> Decimal | None:
    """Voyage embeddings and reranking: input tokens only."""
    return cost_usd("voyage", model, llm.TokenUsage(input=tokens))
