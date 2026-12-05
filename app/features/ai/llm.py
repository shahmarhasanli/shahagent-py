"""Model layer: every chat-model call in the app goes through here, on LangChain.

A provider is a `ProviderProfile`. It builds the LangChain chat model and turns our options into
that provider's parameters (effort, prompt caching, strict tools, refusal fallback), and it reads
the reply back the same way for every provider: a finish reason and token usage. Callers never
touch a provider SDK, so adding OpenAI, DeepSeek or Gemini means adding a profile.

Only Anthropic is registered today. The Message Batches API has no LangChain equivalent, so
`knowledge/context.py` keeps using the Anthropic SDK for it (`get_client`), behind
`Supports.batches`.

LangSmith tracing is off unless `LANGSMITH_TRACING_ENABLED` is set: it would send conversations to
an outside service.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass

import anthropic
from langchain_core.exceptions import ModelError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.runnables import Runnable

from app.config import get_settings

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
        raise NotImplementedError

    def finish(self, message: AIMessage) -> str:
        raise NotImplementedError

    def refusal(self, message: AIMessage) -> str | None:
        """Why the model declined, when it says."""
        return None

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


PROFILES: dict[str, ProviderProfile] = {p.name: p for p in (AnthropicProfile(),)}
KNOWN_PROVIDERS = {"anthropic", "openai", "deepseek", "gemini"}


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
    message = await runnable.ainvoke(messages, **p.call_options(cache=cache))
    finish = p.finish(message)
    return Reply(message, finish, p.usage(message), p.refusal(message) if finish == REFUSED else None)


async def structured(
    ref: ModelRef, messages: list, schema: dict, *, max_tokens: int, effort: str | None = None
) -> tuple[dict, TokenUsage]:
    """A JSON-schema result. Raises ValueError when the model didn't return one."""
    p = profile(ref.provider)
    if not p.supports.structured_output:
        raise ValueError(f"{ref.provider} models can't return structured output here")
    chat = p.chat_model(ref.model, max_tokens=max_tokens, effort=effort if p.supports.effort else None)
    out = await chat.with_structured_output(schema, method="json_schema", include_raw=True).ainvoke(messages)
    usage = p.usage(out["raw"])
    if out.get("parsing_error") is not None or not isinstance(out.get("parsed"), dict):
        raise ValueError(f"The model didn't return the expected JSON: {out.get('parsing_error')}")
    return out["parsed"], usage
