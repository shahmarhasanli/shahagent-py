"""Model layer: every chat-model call in the app goes through here, on LangChain.

A provider is a `ProviderProfile`. It builds the LangChain chat model and turns our options into
that provider's parameters (effort, prompt caching, strict tools, refusal fallback), and it reads
the reply back the same way for every provider: a finish reason and token usage. Callers never
touch a provider SDK, so adding OpenAI, DeepSeek or Gemini means adding a profile.

Profiles: `anthropic` (always), and `openai`, `deepseek`, `gemini` when their LangChain package
(dependency group `providers`) and API key are present. A model id may name its provider
("openai:gpt-5.2"); a bare id belongs to AI_PROVIDER. Features a provider lacks are left out of
its requests (`Supports`). The Message Batches API has no LangChain equivalent, so
`knowledge/context.py` keeps using the Anthropic SDK for it (`get_client`), for Claude models only.

LangSmith tracing is off unless `LANGSMITH_TRACING_ENABLED` is set: it would send conversations to
an outside service.
"""

from __future__ import annotations

import base64
import importlib.util
import os
import time
from dataclasses import dataclass

import anthropic
import httpx
from langchain_core.exceptions import ModelError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.runnables import Runnable

from app.config import get_settings
from app.core import metrics, tracing

FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Normalised finish reasons.
TOOLS = "tools"  # the model asked for tool calls
DONE = "done"  # a final answer
REFUSED = "refused"  # the model declined
TRUNCATED = "truncated"  # cut off by max_tokens
PAUSED = "paused"  # the provider paused a long turn; send the conversation again to continue


def _tracing_off_unless_enabled() -> None:
    if not get_settings().langsmith_tracing_enabled:
        for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
            os.environ[name] = "false"


_tracing_off_unless_enabled()


# ---------- model references ----------


@dataclass(frozen=True)
class ModelRef:
    provider: str
    model: str

    @classmethod
    def parse(cls, value: str, provider: str | None = None) -> ModelRef:
        """ "anthropic:claude-opus-5-5", or a bare model id for `provider` (default: AI_PROVIDER).
        A prefix only counts as a provider when it names one, since some model ids contain ':'."""
        prefix, sep, rest = value.partition(":")
        if sep and prefix in KNOWN_PROVIDERS:
            return cls(prefix, rest)
        return cls(provider or get_settings().ai_provider, value)

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}"


# ---------- what a reply says, the same for every provider ----------


@dataclass
class TokenUsage:
    input: int = 0  # uncached input
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __iadd__(self, other: TokenUsage) -> TokenUsage:
        self.input += other.input
        self.output += other.output
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write
        return self


@dataclass(frozen=True)
class CacheWeights:
    """What a cached input token costs, in uncached input tokens. Used for the token budget, so
    every provider and purpose is counted the same way; money cost uses the real prices."""

    read: float = 1.0
    write_5m: float = 1.0
    write_1h: float = 1.0


@dataclass(frozen=True)
class Supports:
    effort: bool = False
    strict_tools: bool = False
    prompt_cache: bool = False  # explicit cache breakpoints (others cache automatically or not at all)
    refusal_fallback: bool = False
    batches: bool = False
    pdf_input: bool = False
    structured_output: bool = False


def text_of(message: AIMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content.strip()
    return "\n".join(b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text").strip()


# ---------- errors ----------


def is_model_error(e: BaseException) -> bool:
    """A failure reported by the model provider (as opposed to a bug in our code)."""
    return isinstance(e, ModelError | anthropic.APIError)


def is_transient(e: BaseException) -> bool:
    """Worth retrying later: the provider is unreachable, overloaded or rate limiting."""
    if isinstance(e, ModelError):
        return bool(getattr(e, "is_retryable", False))
    return isinstance(e, anthropic.APIConnectionError | anthropic.RateLimitError | anthropic.InternalServerError)


def describe(e: BaseException) -> str:
    if isinstance(e, anthropic.APIStatusError):
        return f"{e.status_code}: {e.message}"
    if isinstance(e, anthropic.APIConnectionError):
        return "Could not reach the model provider"
    return f"{type(e).__name__}: {e}"


# ---------- providers ----------


class ProviderProfile:
    name: str
    supports: Supports
    cache_weights = CacheWeights()

    def available(self) -> bool:
        raise NotImplementedError

    def chat_model(
        self,
        model: str,
        *,
        max_tokens: int,
        effort: str | None = None,
        refusal_fallback: bool = False,
        thinking: dict | None = None,
    ) -> BaseChatModel:
        raise NotImplementedError

    def bind_tools(self, chat: BaseChatModel, tools: list[dict]) -> Runnable:
        """`tools`: {name, description, input_schema} as `Tool.definition()` gives them."""
        raise NotImplementedError

    def system_message(self, parts: list[str], *, cache_ttl: str | None = None) -> SystemMessage:
        """System prompt from its parts, stable first. `cache_ttl` marks the last part as a cache
        breakpoint where the provider takes one ("5m" or "1h")."""
        return SystemMessage("\n\n".join(parts))

    def call_options(self, *, cache: bool) -> dict:
        """Per-call options, e.g. automatic prompt caching over the whole request."""
        return {}

    def pdf_block(self, data: bytes) -> dict:
        """A PDF as LangChain's standard file block; the provider package converts it."""
        return {
            "type": "file",
            "base64": base64.standard_b64encode(data).decode("ascii"),
            "mime_type": "application/pdf",
        }

    def finish(self, message: AIMessage) -> str:
        """From LangChain's provider-neutral `normalized_finish_reason`."""
        meta = message.response_metadata or {}
        if meta.get("finish_state") == "suspended":
            return PAUSED
        reason = meta.get("normalized_finish_reason")
        if reason in ("refusal", "content_filter"):
            return REFUSED
        if message.tool_calls:
            return TOOLS
        return TRUNCATED if reason == "length" else DONE

    def refusal(self, message: AIMessage) -> str | None:
        """Why the model declined, when it says."""
        text = (message.additional_kwargs or {}).get("refusal")
        return text if isinstance(text, str) and text else None

    def usage(self, message: AIMessage) -> TokenUsage:
        um = message.usage_metadata or {}
        details = um.get("input_token_details") or {}
        cache_read = details.get("cache_read") or 0
        cache_write = details.get("cache_creation") or 0
        return TokenUsage(
            input=max(0, (um.get("input_tokens") or 0) - cache_read - cache_write),
            output=um.get("output_tokens") or 0,
            cache_read=cache_read,
            cache_write=cache_write,
        )


_ANTHROPIC_FINISH = {"tool_use": TOOLS, "refusal": REFUSED, "pause_turn": PAUSED, "max_tokens": TRUNCATED}


class AnthropicProfile(ProviderProfile):
    name = "anthropic"
    cache_weights = CacheWeights(read=0.1, write_5m=1.25, write_1h=2.0)
    supports = Supports(
        effort=True,
        strict_tools=True,
        prompt_cache=True,
        refusal_fallback=True,
        batches=True,
        pdf_input=True,
        structured_output=True,
    )

    def available(self) -> bool:
        return True  # with no key in settings the SDK resolves credentials itself

    def chat_model(self, model, *, max_tokens, effort=None, refusal_fallback=False, thinking=None):
        from langchain_anthropic import ChatAnthropic

        options: dict = {}
        if refusal_fallback:
            options["betas"] = [FALLBACK_BETA]
            options["model_kwargs"] = {"fallbacks": "default"}
        if effort:
            options["effort"] = effort
        if thinking is not None:
            options["thinking"] = thinking
        return ChatAnthropic(
            model=model, max_tokens=max_tokens, async_client=get_client(), disable_streaming=True, **options
        )

    def bind_tools(self, chat, tools):
        return chat.bind_tools(tools, strict=True) if tools else chat

    def system_message(self, parts, *, cache_ttl=None):
        blocks: list[dict] = [{"type": "text", "text": p} for p in parts]
        if cache_ttl and blocks:
            blocks[-1]["cache_control"] = {"type": "ephemeral", **({"ttl": cache_ttl} if cache_ttl != "5m" else {})}
        return SystemMessage(blocks)

    def call_options(self, *, cache):
        return {"cache_control": {"type": "ephemeral"}} if cache else {}

    def pdf_block(self, data):
        return {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": base64.standard_b64encode(data).decode("ascii"),
            },
        }

    def finish(self, message):
        meta = message.response_metadata or {}
        reason = meta.get("stop_reason") or meta.get("finish_reason")
        if reason in _ANTHROPIC_FINISH:
            return _ANTHROPIC_FINISH[reason]
        return TOOLS if message.tool_calls else DONE

    def refusal(self, message):
        details = (message.response_metadata or {}).get("stop_details") or {}
        return details.get("explanation") if isinstance(details, dict) else getattr(details, "explanation", None)

    def usage(self, message):
        u = super().usage(message)
        details = (message.usage_metadata or {}).get("input_token_details") or {}
        # With per-TTL cache writes reported, LangChain zeroes the generic count.
        ttl_writes = (details.get("ephemeral_5m_input_tokens") or 0) + (details.get("ephemeral_1h_input_tokens") or 0)
        if ttl_writes and not u.cache_write:
            u.input = max(0, u.input - ttl_writes)
            u.cache_write = ttl_writes
        return u


_EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh"]


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def _with_effort(chat: BaseChatModel, effort: str | None) -> BaseChatModel:
    """Our effort as the model's `reasoning_effort`, using LangChain's model profile: the highest
    level the model offers at or below ours (`max` is ours alone and becomes the top level). A
    model with no known reasoning setting gets none, so the request stays valid."""
    profile = getattr(chat, "profile", None) or {}
    levels = [lvl for lvl in _EFFORT_ORDER if lvl in (profile.get("reasoning_effort_levels") or [])]
    if not effort or not (levels or profile.get("reasoning_output")):
        return chat
    wanted = "xhigh" if effort == "max" else effort
    if levels:
        rank = _EFFORT_ORDER.index(wanted) if wanted in _EFFORT_ORDER else _EFFORT_ORDER.index("medium")
        below = [lvl for lvl in levels if _EFFORT_ORDER.index(lvl) <= rank and lvl != "none"]
        wanted = below[-1] if below else levels[0]
    return chat.model_copy(update={"reasoning_effort": wanted})


def openai_tool(tool: dict, *, strict: bool) -> dict:
    function = {"name": tool["name"], "description": tool["description"], "parameters": tool["input_schema"]}
    if strict:
        function["strict"] = True
    return {"type": "function", "function": function}


class OpenAIProfile(ProviderProfile):
    """OpenAI Chat Completions. Prompt caching is automatic; refusals come back as `refusal`."""

    name = "openai"
    cache_weights = CacheWeights(read=0.1)  # automatic caching: no write surcharge
    supports = Supports(effort=True, strict_tools=True, pdf_input=True, structured_output=True)

    def available(self) -> bool:
        return _installed("langchain_openai") and bool(get_settings().openai_api_key)

    def chat_model(self, model, *, max_tokens, effort=None, refusal_fallback=False, thinking=None):
        from langchain_openai import ChatOpenAI

        chat = ChatOpenAI(
            model=model,
            max_tokens=max_tokens,
            api_key=get_settings().openai_api_key,
            http_async_client=_http_client(self.name),
            disable_streaming=True,
        )
        return _with_effort(chat, effort)

    def bind_tools(self, chat, tools):
        if not tools:
            return chat
        # Workspace tools (MCP, APIs) may be non-strict; strict=None keeps each tool's own flag.
        all_strict = all(t.get("strict", True) for t in tools)
        specs = [openai_tool(t, strict=t.get("strict", True)) for t in tools]
        return chat.bind_tools(specs, strict=True if all_strict else None)


class DeepSeekProfile(ProviderProfile):
    """DeepSeek's OpenAI-compatible API. No effort setting; strict tools need its beta endpoint,
    so tools are sent without `strict` and the tools validate their own input. Context caching
    is automatic. No PDF input, and JSON-schema output isn't offered."""

    name = "deepseek"
    cache_weights = CacheWeights(read=0.1)
    supports = Supports()

    def available(self) -> bool:
        return _installed("langchain_deepseek") and bool(get_settings().deepseek_api_key)

    def chat_model(self, model, *, max_tokens, effort=None, refusal_fallback=False, thinking=None):
        from langchain_deepseek import ChatDeepSeek

        return ChatDeepSeek(
            model=model,
            max_tokens=max_tokens,
            api_key=get_settings().deepseek_api_key,
            http_async_client=_http_client(self.name),
            disable_streaming=True,
        )

    def bind_tools(self, chat, tools):
        return chat.bind_tools([openai_tool(t, strict=False) for t in tools]) if tools else chat


def gemini_schema(schema):
    """Our nullable fields (`"type": ["string", "null"]`) as `anyOf`, the form LangChain's Gemini
    converter turns into `nullable`; Gemini rejects `additionalProperties`."""
    if isinstance(schema, list):
        return [gemini_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: gemini_schema(v) for k, v in schema.items() if k != "additionalProperties"}
    kind = schema.get("type")
    if isinstance(kind, list):
        del out["type"]
        out["anyOf"] = [{"type": t} for t in kind]
    return out


class GeminiProfile(ProviderProfile):
    """Google Gemini (Developer API). Effort is the thinking level; caching is implicit; safety
    blocks count as refusals."""

    name = "gemini"
    cache_weights = CacheWeights(read=0.25)  # implicit caching discount
    supports = Supports(effort=True, pdf_input=True, structured_output=True)

    def available(self) -> bool:
        return _installed("langchain_google_genai") and bool(get_settings().google_api_key)

    def chat_model(self, model, *, max_tokens, effort=None, refusal_fallback=False, thinking=None):
        from langchain_google_genai import ChatGoogleGenerativeAI

        transport = http_transport(self.name)
        chat = ChatGoogleGenerativeAI(
            model=model,
            max_output_tokens=max_tokens,
            google_api_key=get_settings().google_api_key,
            disable_streaming=True,
            **({"client_args": {"transport": transport}} if transport is not None else {}),
        )
        return _with_effort(chat, effort)

    def bind_tools(self, chat, tools):
        if not tools:
            return chat
        specs = [{**t, "input_schema": gemini_schema(t["input_schema"])} for t in tools]
        return chat.bind_tools([openai_tool(t, strict=False) for t in specs])


PROFILES: dict[str, ProviderProfile] = {
    p.name: p for p in (AnthropicProfile(), OpenAIProfile(), DeepSeekProfile(), GeminiProfile())
}
KNOWN_PROVIDERS = set(PROFILES)


def billed_tokens(provider: str, usage: TokenUsage, *, batch: bool = False, cache_ttl: str = "5m") -> int:
    """Tokens counted against the token budget: output plus input weighted the way the provider
    bills cache reads and writes, halved for batch jobs."""
    p = PROFILES.get(provider)
    w = p.cache_weights if p else CacheWeights()
    write = w.write_1h if cache_ttl == "1h" else w.write_5m
    total = usage.input + usage.output + usage.cache_read * w.read + usage.cache_write * write
    return round(total * (0.5 if batch else 1.0))


def available_providers() -> list[str]:
    return [name for name, p in PROFILES.items() if p.available()]


def http_transport(provider: str) -> httpx.AsyncBaseTransport | None:
    """HTTP transport for a provider's SDK; None lets the SDK make its own (tests pass a mock)."""
    return None


def _http_client(provider: str) -> httpx.AsyncClient | None:
    transport = http_transport(provider)
    return httpx.AsyncClient(transport=transport) if transport is not None else None


class ProviderUnavailable(Exception):
    pass


def profile(provider: str) -> ProviderProfile:
    p = PROFILES.get(provider)
    if p is None or not p.available():
        raise ProviderUnavailable(f"The model provider {provider!r} is not available on this server")
    return p


# ---------- the shared Anthropic SDK client ----------

_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    """Shared by every ChatAnthropic and by the Message Batches calls (tests replace it)."""
    global _client
    if _client is None:
        key = get_settings().anthropic_api_key
        # With no key in settings, the SDK resolves credentials itself (env vars, `ant auth login` profile).
        _client = anthropic.AsyncAnthropic(api_key=key) if key else anthropic.AsyncAnthropic()
    return _client


# ---------- one call ----------


@dataclass
class Reply:
    message: AIMessage
    finish: str
    usage: TokenUsage
    refusal: str | None = None

    @property
    def text(self) -> str:
        return text_of(self.message)


def _model_span(ref: ModelRef, max_tokens: int, messages: list):
    """A span per model call, with the GenAI semantic-convention attributes."""
    attrs = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": ref.provider,
        "gen_ai.request.model": ref.model,
        "gen_ai.request.max_tokens": max_tokens,
    }
    if tracing.capture_content():
        attrs["gen_ai.input.messages"] = tracing.content(
            [{"role": getattr(m, "type", "user"), "content": getattr(m, "content", m)} for m in messages]
        )
    return tracing.span(f"chat {ref.model}", attrs)


def _end_model_span(current, usage: TokenUsage, finish: str, message) -> None:
    current.set_attributes(
        {
            # The convention's input count includes cached tokens.
            "gen_ai.usage.input_tokens": usage.input + usage.cache_read + usage.cache_write,
            "gen_ai.usage.output_tokens": usage.output,
            "gen_ai.usage.cache_read.input_tokens": usage.cache_read,
            "gen_ai.usage.cache_creation.input_tokens": usage.cache_write,
            "gen_ai.response.finish_reasons": [finish],
        }
    )
    if tracing.capture_content() and isinstance(message, AIMessage):
        current.set_attribute(
            "gen_ai.output.messages", tracing.content([{"role": "assistant", "content": message.content}])
        )


async def complete(
    ref: ModelRef,
    messages: list,
    *,
    max_tokens: int,
    effort: str | None = None,
    tools: list[dict] | None = None,
    cache: bool = False,
    refusal_fallback: bool = False,
    thinking: dict | None = None,
) -> Reply:
    """One model call. `messages` are LangChain messages (system first, if any)."""
    p = profile(ref.provider)
    chat = p.chat_model(
        ref.model,
        max_tokens=max_tokens,
        effort=effort if p.supports.effort else None,
        refusal_fallback=refusal_fallback and p.supports.refusal_fallback,
        thinking=thinking,
    )
    runnable = p.bind_tools(chat, tools or [])
    with _model_span(ref, max_tokens, messages) as current:
        started = time.perf_counter()
        message = await runnable.ainvoke(messages, **p.call_options(cache=cache))
        metrics.model_call(ref.provider, ref.model, time.perf_counter() - started)
        finish = p.finish(message)
        reply = Reply(message, finish, p.usage(message), p.refusal(message) if finish == REFUSED else None)
        _end_model_span(current, reply.usage, finish, message)
    return reply


async def structured(
    ref: ModelRef, messages: list, schema: dict, *, max_tokens: int, effort: str | None = None
) -> tuple[dict, TokenUsage]:
    """A JSON-schema result. Raises ValueError when the model didn't return one."""
    p = profile(ref.provider)
    if not p.supports.structured_output:
        raise ValueError(f"{ref.provider} models can't return structured output here")
    chat = p.chat_model(ref.model, max_tokens=max_tokens, effort=effort if p.supports.effort else None)
    with _model_span(ref, max_tokens, messages) as current:
        started = time.perf_counter()
        out = await chat.with_structured_output(schema, method="json_schema", include_raw=True).ainvoke(messages)
        metrics.model_call(ref.provider, ref.model, time.perf_counter() - started)
        usage = p.usage(out["raw"])
        _end_model_span(current, usage, p.finish(out["raw"]), out["raw"])
    if out.get("parsing_error") is not None or not isinstance(out.get("parsed"), dict):
        raise ValueError(f"The model didn't return the expected JSON: {out.get('parsing_error')}")
    return out["parsed"], usage
