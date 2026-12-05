"""What AI use costs: prices from AI_MODEL_PRICES, a monthly USD limit per workspace next to the
token limit (whichever is reached first stops the AI), and this month's breakdown."""

import pytest

from app.config import get_settings
from tests.conftest import response, text_block
from tests.test_ai_drafts import _conversation, _draft
from tests.test_hardening import _second_workspace
from tests.test_model_layer import _reply, _runs

# USD per million tokens, high so one fake reply (100 in, 20 out) costs exactly $1.00. Cache prices
# follow the cache weights.
OPUS = {"input": 5000, "output": 25000}


@pytest.fixture
def prices(monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_model_prices", {"anthropic:claude-opus-5-5": OPUS})


async def _usage(client, headers):
    return (await client.get("/api/ai/usage", headers=headers)).json()


async def test_a_run_costs_what_the_configured_prices_say(client, owner, fake_claude, prices):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")], cache_read=500))
    await _reply(client, owner, conv)
    run = (await _runs(client, owner, conv))[0]
    # 100 in + 20 out = $1.00, plus 500 cache reads at a tenth of the input price
    assert float(run["cost_usd"]) == pytest.approx(1.0 + 500 * 500 / 1e6)
    usage = await _usage(client, owner)
    assert float(usage["cost_used_usd"]) == pytest.approx(float(run["cost_usd"]))
    assert usage["unpriced_models"] == []


async def test_a_model_without_a_price_has_no_cost_and_is_listed(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")]))
    await _reply(client, owner, conv)
    assert (await _runs(client, owner, conv))[0]["cost_usd"] is None
    usage = await _usage(client, owner)
    assert float(usage["cost_used_usd"]) == 0 and usage["unpriced_models"] == ["anthropic:claude-opus-5-5"]


async def test_the_usd_limit_stops_replies_and_drafts_before_the_token_limit(client, owner, fake_claude, prices):
    r = await client.patch("/api/ai/settings", headers=owner, json={"monthly_cost_limit_usd": 1})
    assert r.status_code == 200 and float(r.json()["monthly_cost_limit_usd"]) == 1
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("First answer")]))  # costs exactly $1.00
    assert (await _reply(client, owner, conv))["body"] == "First answer"

    usage = await _usage(client, owner)
    assert usage["limited_by"] == "cost" and usage["tokens_used"] < usage["token_limit"]
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "And Sunday?", "auto_reply": False}
    )
    assert await _reply(client, owner, conv) is None
    assert len(fake.calls) == 1
    msgs = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    assert any(m["is_internal"] and "cost limit" in m["body"] for m in msgs)
    draft = await _draft(client, owner, conv)
    assert draft.status_code == 409 and "cost limit" in draft.json()["detail"]


async def test_near_a_limit_the_usage_says_so(client, owner, fake_claude, prices):
    await client.patch("/api/ai/settings", headers=owner, json={"monthly_cost_limit_usd": 1.2})
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")]))  # $1.00 of $1.20
    await _reply(client, owner, conv)
    usage = await _usage(client, owner)
    assert usage["near_limit"] is True and usage["limited_by"] is None


async def test_a_usd_limit_needs_a_price_for_the_workspace_model(client, owner):
    r = await client.patch("/api/ai/settings", headers=owner, json={"monthly_cost_limit_usd": 50})
    assert r.status_code == 422 and "AI_MODEL_PRICES" in r.json()["detail"]
    settings = (await client.get("/api/ai/settings", headers=owner)).json()
    assert settings["monthly_cost_limit_usd"] is None  # nothing was saved


async def test_the_breakdown_adds_up_and_stays_in_its_workspace(client, owner, fake_claude, prices):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")]), response([text_block("A draft")]))
    await _reply(client, owner, conv)
    assert (await _draft(client, owner, conv)).status_code == 200
    usage = await _usage(client, owner)
    assert {r["purpose"] for r in usage["by_purpose"]} == {"reply", "draft"}
    for part in ("by_purpose", "by_model", "daily"):
        assert sum(r["billed_tokens"] for r in usage[part]) == usage["tokens_used"]
        assert sum(r["runs"] for r in usage[part]) == usage["runs"] == 2
        assert sum(float(r["cost_usd"]) for r in usage[part]) == pytest.approx(float(usage["cost_used_usd"]))
    assert usage["by_model"][0]["model"] == "claude-opus-5-5"

    other = await _usage(client, await _second_workspace(client))
    assert other["runs"] == 0 and other["by_purpose"] == [] and other["daily"] == []
