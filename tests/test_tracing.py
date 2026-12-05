"""OpenTelemetry spans for AI runs: nested model and tool spans with token counts, the workspace and
run IDs, and no conversation text unless content capture is turned on."""

import pytest

from app.config import get_settings
from app.core.tracing import setup_tracing
from tests.conftest import response, text_block, tool_block
from tests.test_agent_tools import EMAIL, PHONE, _start
from tests.test_model_layer import _runs

trace = pytest.importorskip("opentelemetry.trace")
sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

CUSTOMER_TEXT = "Hi"
REPLY_TEXT = "You're verified."
_EXPORTER = InMemorySpanExporter()


@pytest.fixture
def spans():
    if not isinstance(trace.get_tracer_provider(), sdk_trace.TracerProvider):
        provider = sdk_trace.TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
        trace.set_tracer_provider(provider)
    _EXPORTER.clear()
    return _EXPORTER


async def _run_with_a_tool(client, owner, fake_claude):
    _, conv = await _start(client, owner, body=CUSTOMER_TEXT)
    fake_claude(
        response([tool_block("v", "verify_customer", {"email": EMAIL, "phone": PHONE})], stop_reason="tool_use"),
        response([text_block(REPLY_TEXT)], cache_read=300),
    )
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200
    return (await _runs(client, owner, conv))[0]


def _values(span) -> str:
    return " ".join(str(v) for v in span.attributes.values())


async def test_an_agent_run_is_traced_as_nested_model_and_tool_spans(client, owner, fake_claude, spans):
    run = await _run_with_a_tool(client, owner, fake_claude)
    finished = {s.name: s for s in spans.get_finished_spans()}
    agent = finished["invoke_agent"]
    chats = [s for s in spans.get_finished_spans() if s.name == "chat claude-opus-5-5"]
    tool = finished["execute_tool verify_customer"]
    assert len(chats) == 2 and all(c.parent.span_id == agent.context.span_id for c in chats + [tool])
    assert chats[1].attributes["gen_ai.usage.input_tokens"] == 400  # 100 uncached + 300 cache reads
    assert chats[1].attributes["gen_ai.usage.cache_read.input_tokens"] == 300
    assert chats[1].attributes["gen_ai.response.finish_reasons"] == ("done",)
    assert tool.attributes["ai.tool.ok"] is True
    for span in (agent, tool, *chats):
        assert span.attributes["tenant.id"] == owner["X-Tenant-Id"] and span.attributes["ai.run_id"] == run["id"]
        assert REPLY_TEXT not in _values(span) and EMAIL not in _values(span)  # no content by default
        assert "gen_ai.input.messages" not in span.attributes


async def test_content_capture_puts_prompts_and_replies_on_the_spans(client, owner, fake_claude, spans, monkeypatch):
    monkeypatch.setattr(get_settings(), "otel_capture_content", True)
    await _run_with_a_tool(client, owner, fake_claude)
    chats = [s for s in spans.get_finished_spans() if s.name.startswith("chat ")]
    assert CUSTOMER_TEXT in chats[0].attributes["gen_ai.input.messages"]
    assert REPLY_TEXT in chats[1].attributes["gen_ai.output.messages"]
    tool = next(s for s in spans.get_finished_spans() if s.name.startswith("execute_tool"))
    assert EMAIL in tool.attributes["gen_ai.tool.call.arguments"]


def test_tracing_stays_off_without_an_endpoint():
    assert get_settings().otel_exporter_otlp_endpoint is None
    assert setup_tracing(object(), object()) is False
