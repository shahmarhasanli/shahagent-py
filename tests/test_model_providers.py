"""OpenAI, DeepSeek and Gemini through the model layer. A mock HTTP server answers in each provider's
own format, so the real SDKs and LangChain's converters run: what is checked is the request that
would go out and how the reply is read. No network calls."""

import json

import httpx
import pytest

from app.config import get_settings
from app.features.ai import llm
from tests.conftest import response, text_block
from tests.test_agent_tools import _notes
from tests.test_ai_drafts import _conversation
from tests.test_hardening import _second_workspace
from tests.test_knowledge_quality import CONTEXT, _search_titles, _set_contextual
from tests.test_knowledge_structure import _doc, _scanned_pdf, _upload

HOSTS = {
    "api.openai.com": "openai",
    "api.deepseek.com": "deepseek",
    "generativelanguage.googleapis.com": "gemini",
}


class ProviderServer:
    """Scripted replies per provider, in order; `requests` holds each request's JSON body."""

    def __init__(self):
        self.replies: dict[str, list[dict]] = {p: [] for p in HOSTS.values()}
        self.requests: dict[str, list[dict]] = {p: [] for p in HOSTS.values()}

    def script(self, provider: str, *bodies: dict) -> None:
        self.replies[provider].extend(bodies)

    def handle(self, request: httpx.Request) -> httpx.Response:
        provider = HOSTS[request.url.host]
        self.requests[provider].append(json.loads(request.content or b"{}"))
        return httpx.Response(200, json=self.replies[provider].pop(0))


@pytest.fixture
def providers(monkeypatch):
    """Set up OpenAI, DeepSeek and Gemini on this server, answered by a ProviderServer."""
    for key in ("openai_api_key", "deepseek_api_key", "google_api_key"):
        monkeypatch.setattr(get_settings(), key, "test-key")
    server = ProviderServer()
    monkeypatch.setattr(llm, "http_transport", lambda provider: httpx.MockTransport(server.handle))
    return server


def openai_reply(text=None, tool_calls=(), refusal=None, cached=0):
    message = {"role": "assistant", "content": text, "refusal": refusal}
    if tool_calls:
        message["tool_calls"] = [
            {"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for id_, name, args in tool_calls
        ]
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": cached},
        },
    }


def gemini_reply(text=None, call=None, finish="STOP"):
    parts = [{"functionCall": {"name": call[0], "args": call[1]}}] if call else [{"text": text}] if text else []
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20, "totalTokenCount": 120},
    }


async def _use(client, owner, provider, model):
    r = await client.patch("/api/ai/settings", headers=owner, json={"provider": provider, "model": model})
    assert r.status_code == 200, r.text
    return r.json()


async def _reply(client, owner, conv):
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200, r.text
    return r.json()


async def _run(client, owner, conv):
    return (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]


# ---------- choosing a provider ----------


async def test_settings_list_only_the_providers_set_up_on_this_server(client, owner, monkeypatch):
    assert (await client.get("/api/ai/settings", headers=owner)).json()["providers"] == ["anthropic"]
    monkeypatch.setattr(get_settings(), "openai_api_key", "test-key")
    settings = (await client.get("/api/ai/settings", headers=owner)).json()
    assert settings["providers"] == ["anthropic", "openai"] and settings["provider"] is None


async def test_a_provider_this_server_cant_use_is_refused(client, owner, providers, monkeypatch):
    monkeypatch.setattr(get_settings(), "google_api_key", None)
    for body in (
        {"provider": "gemini", "model": "gemini-3-pro-preview"},  # no key
        {"provider": "mistral", "model": "x"},  # unknown
        {"provider": "openai", "model": "deepseek:deepseek-chat"},  # the model names another provider
        {"provider": "openai"},  # no model for a provider other than the server's
    ):
        r = await client.patch("/api/ai/settings", headers=owner, json=body)
        assert r.status_code == 422, body
    assert (await client.get("/api/ai/settings", headers=owner)).json()["provider"] is None


async def test_another_workspaces_provider_doesnt_apply(client, owner, providers, fake_claude):
    other = await _second_workspace(client)
    await _use(client, other, "openai", "gpt-5.2")
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Hi")]))
    await _reply(client, owner, conv)
    assert len(fake.calls) == 1 and providers.requests["openai"] == []


# ---------- OpenAI ----------


async def test_a_workspace_on_openai_runs_the_tool_loop_through_openai(client, owner, providers):
    await _use(client, owner, "openai", "gpt-5.2")
    _, conv = await _conversation(client, owner)
    providers.script(
        "openai",
        openai_reply(tool_calls=[("call_1", "remember_fact", {"fact": "asks about Saturday"})]),
        openai_reply("Yes, 10:00 to 14:00.", cached=60),
    )
    assert (await _reply(client, owner, conv))["body"] == "Yes, 10:00 to 14:00."

    first, second = providers.requests["openai"]
    assert first["model"] == "gpt-5.2" and first["reasoning_effort"] == "medium"
    assert all(t["function"]["strict"] is True for t in first["tools"])
    assert first["messages"][0]["role"] == "system" and "customer-facing assistant" in first["messages"][0]["content"]
    tool_result = second["messages"][-1]
    assert tool_result["role"] == "tool" and tool_result["tool_call_id"] == "call_1"

    run = await _run(client, owner, conv)
    assert run["provider"] == "openai" and run["model"] == "gpt-5.2" and run["status"] == "completed"
    assert (run["input_tokens"], run["cache_read_tokens"], run["output_tokens"]) == (140, 60, 40)
    assert [c["tool"] for c in run["tool_calls"]] == ["remember_fact"]


async def test_an_openai_refusal_hands_the_conversation_to_a_human(client, owner, providers):
    await _use(client, owner, "openai", "gpt-5.2")
    _, conv = await _conversation(client, owner)
    providers.script("openai", openai_reply(refusal="I can't help with that."))
    reply = await _reply(client, owner, conv)
    assert "team will get back to you" in reply["body"]
    run = await _run(client, owner, conv)
    assert run["status"] == "refused" and run["error"] == "I can't help with that."
    assert any("AI declined" in n for n in await _notes(client, owner, conv))


async def test_a_model_without_reasoning_gets_no_effort(client, owner, providers):
    await _use(client, owner, "openai", "gpt-4.1")
    _, conv = await _conversation(client, owner)
    providers.script("openai", openai_reply("Hello"))
    await _reply(client, owner, conv)
    assert "reasoning_effort" not in providers.requests["openai"][0]


# ---------- DeepSeek ----------


async def test_deepseek_gets_plain_tools_and_no_effort(client, owner, providers):
    await _use(client, owner, "deepseek", "deepseek-chat")
    _, conv = await _conversation(client, owner)
    providers.script("deepseek", openai_reply("Hello"))
    assert (await _reply(client, owner, conv))["body"] == "Hello"
    (request,) = providers.requests["deepseek"]
    assert request["model"] == "deepseek-chat" and "reasoning_effort" not in request
    assert all("strict" not in t["function"] for t in request["tools"])
    assert (await _run(client, owner, conv))["provider"] == "deepseek"


# ---------- Gemini ----------


async def test_gemini_keeps_nullable_fields_and_runs_the_tool_loop(client, owner, providers):
    await _use(client, owner, "gemini", "gemini-3-pro-preview")
    _, conv = await _conversation(client, owner)
    providers.script(
        "gemini",
        gemini_reply(
            call=("update_contact_details", {"name": "Aysel", "email": None, "phone": None, "language": "az"})
        ),
        gemini_reply("Bəli, şənbə açığıq."),
    )
    assert (await _reply(client, owner, conv))["body"] == "Bəli, şənbə açığıq."

    first, second = providers.requests["gemini"]
    declarations = {d["name"]: d for d in first["tools"][0]["functionDeclarations"]}
    email = declarations["update_contact_details"]["parameters"]["properties"]["email"]
    assert email == {"type": "STRING", "nullable": True}  # null stays a valid answer
    # Gemini 3 offers low and high; the workspace's medium becomes the highest level not above it.
    assert first["generationConfig"]["thinkingConfig"]["thinking_level"] == "LOW"
    assert "functionResponse" in json.dumps(second["contents"][-1])
    run = await _run(client, owner, conv)
    assert run["provider"] == "gemini" and run["tool_calls"][0]["ok"] is True


async def test_a_gemini_safety_block_counts_as_a_refusal(client, owner, providers):
    await _use(client, owner, "gemini", "gemini-3-pro-preview")
    _, conv = await _conversation(client, owner)
    providers.script("gemini", gemini_reply(finish="SAFETY"))
    await _reply(client, owner, conv)
    assert (await _run(client, owner, conv))["status"] == "refused"


# ---------- knowledge work on other providers ----------


async def test_contexts_from_a_non_claude_model_are_written_live(
    client, owner, providers, fake_claude, add_knowledge, monkeypatch
):
    monkeypatch.setattr(get_settings(), "knowledge_context_model", "openai:gpt-5.2-mini")
    monkeypatch.setattr(get_settings(), "knowledge_context_batch_min_chunks", 1)  # would batch on Claude
    await _set_contextual(client, owner, True)
    fake = fake_claude()
    providers.script("openai", openai_reply(CONTEXT))
    await add_knowledge("Price list", "Dogs: 40 AZN per dose.")
    assert fake.batches.created == {}
    assert await _search_titles(client, owner, "rabies") == ["Price list"]
    assert "Dogs: 40 AZN per dose." in providers.requests["openai"][0]["messages"][0]["content"]


async def test_scanned_pages_are_skipped_when_the_ocr_model_cant_read_pdfs(
    client, owner, providers, ingest, monkeypatch
):
    monkeypatch.setattr(get_settings(), "knowledge_ocr_model", "deepseek:deepseek-chat")
    doc = await _upload(client, owner, "scan.pdf", _scanned_pdf(), "application/pdf")
    await ingest()
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "failed" and "can't read PDF pages" in doc["error"]
    assert providers.requests["deepseek"] == []
