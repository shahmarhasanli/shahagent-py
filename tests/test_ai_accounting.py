"""Token accounting: every token a provider reports is stored, and the monthly token limit counts
`billed_tokens`, weighted the way each provider bills cache reads, cache writes and batches."""

from app.features.ai import llm
from tests.conftest import response, text_block
from tests.test_ai_drafts import _conversation
from tests.test_model_layer import _reply, _runs


async def _usage(client, owner):
    return (await client.get("/api/ai/usage", headers=owner)).json()


async def test_cache_writes_are_stored_and_count_against_the_limit(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")], cache_read=500, cache_write=200))
    await _reply(client, owner, conv)
    run = (await _runs(client, owner, conv))[0]
    assert (run["input_tokens"], run["output_tokens"]) == (100, 20)
    assert (run["cache_read_tokens"], run["cache_write_tokens"]) == (500, 200)
    # 100 in + 20 out + 500 cache reads at a tenth + 200 cache writes at 1.25x
    assert run["billed_tokens"] == 100 + 20 + 50 + 250
    assert (await _usage(client, owner))["tokens_used"] == 420


async def test_the_limit_stops_replies_once_cache_writes_reach_it(client, owner, fake_claude):
    await client.patch("/api/ai/settings", headers=owner, json={"monthly_token_limit": 300})
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")], cache_write=200))  # 120 raw tokens, 370 billed
    await _reply(client, owner, conv)
    usage = await _usage(client, owner)
    assert usage["tokens_used"] == 370 and usage["tokens_used"] >= usage["token_limit"]


def test_each_provider_weights_cached_tokens_its_own_way():
    usage = llm.TokenUsage(input=1000, output=100, cache_read=1000, cache_write=1000)
    assert llm.billed_tokens("anthropic", usage) == 1000 + 100 + 100 + 1250
    assert llm.billed_tokens("anthropic", usage, cache_ttl="1h") == 1000 + 100 + 100 + 2000
    assert llm.billed_tokens("openai", usage) == 1000 + 100 + 100 + 1000  # no write surcharge
    assert llm.billed_tokens("gemini", usage) == 1000 + 100 + 250 + 1000
    assert llm.billed_tokens("anthropic", usage, batch=True) == (1000 + 100 + 100 + 1250) // 2
