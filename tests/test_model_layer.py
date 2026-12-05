"""The model layer (app/features/ai/llm.py) and the agent graph (graph.py): Claude through LangChain
keeps every request option, and every kind of reply takes the right path through the loop."""

from app.features.ai.llm import ModelRef
from tests.conftest import response, text_block, tool_block
from tests.test_agent_tools import _notes
from tests.test_ai_drafts import _conversation


async def _reply(client, owner, conv):
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200, r.text
    return r.json()


async def _runs(client, owner, conv):
    return (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()


async def test_claude_requests_keep_strict_tools_effort_caching_and_refusal_fallback(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("We open at 10.")]))
    await _reply(client, owner, conv)
    call = fake.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["max_tokens"] == 16000
    assert all(t["strict"] is True for t in call["tools"])
    assert call["output_config"] == {"effort": "medium"}
    assert call["cache_control"] == {"type": "ephemeral"}  # automatic caching over the whole request
    assert "server-side-fallback-2026-07-01" in call["betas"] and call["fallbacks"] == "default"
    assert [b["type"] for b in call["system"]] == ["text", "text"]  # stable part, then this conversation
    assert call["messages"] == [{"role": "user", "content": "Is the clinic open on Saturday?"}]


async def test_a_refusal_hands_the_conversation_to_a_human(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake_claude(response([], stop_reason="refusal", stop_details={"type": "refusal", "explanation": "Not allowed"}))
    reply = await _reply(client, owner, conv)
    assert "team will get back to you" in reply["body"]
    run = (await _runs(client, owner, conv))[0]
    assert run["status"] == "refused" and run["error"] == "Not allowed"
    assert any("AI declined" in n for n in await _notes(client, owner, conv))


async def test_a_paused_turn_is_sent_again_to_finish(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Let me check")], stop_reason="pause_turn"), response([text_block("Yes.")]))
    assert (await _reply(client, owner, conv))["body"] == "Yes."
    assert fake.calls[1]["messages"][-1]["role"] == "assistant"  # the paused turn, continued
    assert (await _runs(client, owner, conv))[0]["output_tokens"] == 40


async def test_cache_reads_are_counted_apart_from_input(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")], cache_read=500))
    await _reply(client, owner, conv)
    run = (await _runs(client, owner, conv))[0]
    assert (run["input_tokens"], run["cache_read_tokens"], run["output_tokens"]) == (100, 500, 20)


async def test_too_many_tool_rounds_end_the_run_with_an_error(client, owner, fake_claude, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ai_max_tool_iterations", 2)
    _, conv = await _conversation(client, owner)
    loop = tool_block("m1", "remember_fact", {"fact": "likes Saturdays"})
    fake_claude(*[response([loop], stop_reason="tool_use") for _ in range(2)])
    assert await _reply(client, owner, conv) is None
    run = (await _runs(client, owner, conv))[0]
    assert run["status"] == "error" and run["error"] == "Tool iteration limit reached"


async def test_a_provider_error_is_recorded_on_the_run(client, owner, fake_claude):
    import anthropic
    import httpx

    _, conv = await _conversation(client, owner)
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    fake_claude(anthropic.APIConnectionError(request=request))
    assert await _reply(client, owner, conv) is None
    run = (await _runs(client, owner, conv))[0]
    assert run["status"] == "error" and run["error"] == "Could not reach the model provider"


def test_a_model_id_may_name_its_provider():
    assert ModelRef.parse("anthropic:claude-haiku-5-5") == ModelRef("anthropic", "claude-haiku-5-5")
    assert ModelRef.parse("claude-haiku-5-5") == ModelRef("anthropic", "claude-haiku-5-5")  # AI_PROVIDER
    assert ModelRef.parse("ft:custom:model") == ModelRef("anthropic", "ft:custom:model")  # not a provider


async def test_tokens_used_before_a_failure_still_count(client, owner, fake_claude):
    import anthropic
    import httpx

    _, conv = await _conversation(client, owner)
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    fake_claude(
        response([tool_block("m1", "remember_fact", {"fact": "likes Saturdays"})], stop_reason="tool_use"),
        anthropic.APIConnectionError(request=request),
    )
    assert await _reply(client, owner, conv) is None
    run = (await _runs(client, owner, conv))[0]
    assert run["status"] == "error" and (run["input_tokens"], run["output_tokens"]) == (100, 20)
    assert [c["tool"] for c in run["tool_calls"]] == ["remember_fact"]
