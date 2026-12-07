"""Talking to MCP servers, and handing their published tools to the agent.

- Every call opens a short MCP session (Streamable HTTP through `outbound.guarded_mcp_client`, so
  the SSRF guard applies to every request), does one thing and closes it. No DB session is open
  meanwhile: callers snapshot what they need (`ServerRef`) first.
- `provide` is registered with the agent (`ai.tools.register_tool_provider`): it turns the
  workspace's published tools into agent tools. Their results are untrusted text from another
  system: cut to `max_result_chars` and never logged.
- Errors reach the model as `ToolError`s: `transient` for timeouts and unreachable servers,
  `business` for an error the server returned, `permission` for a blocked address.

This module uses the agent's tool types from `app.features.ai.tools`. `ai/service.py` can't
re-export them without an import cycle (ai.tools imports knowledge.service, which imports
ai.service).
"""

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import outbound, secrets
from app.features.ai import tools as ai_tools
from app.features.ai.tools import (
    CUSTOMER,
    STAFF,
    Tool,
    ToolContext,
    ToolError,
    register_tool_names,
    register_tool_provider,
)
from app.features.mcp_connectors import oauth
from app.features.mcp_connectors.models import McpAuthType, McpServer, McpTool

logger = logging.getLogger(__name__)

USE_CASES = (CUSTOMER, STAFF)  # customer chats, suggested replies
NAME_MAX = ai_tools.TOOL_NAME_MAX


class McpCallError(Exception):
    """A test, discovery or tool call failed. The message is safe to show to staff."""

    def __init__(self, message: str, *, transient: bool = False, blocked: bool = False, auth: bool = False):
        super().__init__(message)
        self.transient = transient
        self.blocked = blocked
        self.auth = auth  # the server refused the credential, or the OAuth sign-in needs renewing


@dataclass(frozen=True)
class ServerRef:
    """What a call needs, copied out of the DB so no session stays open during it."""

    url: str
    auth_type: str
    auth_header_name: str | None
    credential: str | None  # still encrypted
    server_id: str = ""
    tenant_id: str = ""
    oauth_tokens: str | None = None  # still encrypted; oauth.bearer refreshes them

    @classmethod
    def of(cls, server: McpServer) -> "ServerRef":
        return cls(
            server.url,
            server.auth_type,
            server.auth_header_name,
            server.credential,
            server.id,
            server.tenant_id,
            server.oauth_tokens,
        )

    async def auth_headers(self) -> dict[str, str]:
        if self.auth_type != McpAuthType.OAUTH:
            return self.headers()
        try:
            return {"Authorization": f"Bearer {await oauth.bearer(self)}"}
        except oauth.OAuthError as e:
            raise McpCallError(str(e), auth=e.sign_in_again) from None

    def headers(self) -> dict[str, str]:
        if self.auth_type in (McpAuthType.NONE, McpAuthType.OAUTH) or not self.credential:
            return {}
        try:
            value = secrets.decrypt(self.credential)
        except secrets.SecretsUnavailable as e:
            raise McpCallError(str(e)) from None
        if self.auth_type == McpAuthType.BEARER:
            return {"Authorization": f"Bearer {value}"}
        if self.auth_type == McpAuthType.BASIC:
            return {"Authorization": "Basic " + base64.b64encode(value.encode()).decode()}
        return {self.auth_header_name or "X-API-Key": value}


# ---------- calls ----------


def _leaves(e: BaseException) -> list[BaseException]:
    """The MCP client runs in task groups, so failures arrive wrapped in exception groups."""
    if isinstance(e, BaseExceptionGroup):
        return [leaf for inner in e.exceptions for leaf in _leaves(inner)]
    return [e]


def _as_call_error(e: BaseException) -> McpCallError:
    for leaf in _leaves(e):
        if isinstance(leaf, McpCallError):
            return leaf
        if isinstance(leaf, outbound.BlockedDestination):
            return McpCallError(str(leaf), blocked=True)
        if isinstance(leaf, outbound.OutboundError):
            return McpCallError(str(leaf), transient=True)
        if isinstance(leaf, TimeoutError):
            return McpCallError("The MCP server did not answer in time", transient=True)
    leaf = _leaves(e)[0]
    name = type(leaf).__name__
    if name in ("ConnectError", "ConnectTimeout", "ReadTimeout", "RemoteProtocolError", "ReadError"):
        return McpCallError(f"Can't reach the MCP server ({name})", transient=True)
    if name == "HTTPStatusError":
        status = getattr(getattr(leaf, "response", None), "status_code", None)
        hint = " Check the server's credentials or sign in again." if status in (401, 403) else ""
        return McpCallError(
            f"The MCP server answered HTTP {status}.{hint}",
            transient=status is not None and status >= 500,
            auth=status in (401, 403),
        )
    message = str(leaf) or name
    return McpCallError(f"MCP error: {message[:300]}")


@asynccontextmanager
async def _session(ref: ServerRef, headers: dict[str, str]) -> AsyncIterator[tuple[ClientSession, object]]:
    client = outbound.guarded_mcp_client(headers=headers)
    async with client, streamable_http_client(ref.url, http_client=client) as (read, write):
        async with ClientSession(read, write) as session:
            yield session, await session.initialize()


async def _run(ref: ServerRef, work):
    """Open a session, run `work(session, initialize result)`, close it; within the outbound timeout."""
    await outbound.check_url(ref.url)  # a clear error before the SDK wraps it
    headers = await ref.auth_headers()  # an OAuth token is refreshed here, before the session opens
    try:
        async with asyncio.timeout(get_settings().outbound_timeout_seconds * 2):
            async with _session(ref, headers) as (session, init):
                return await work(session, init)
    except McpCallError:
        raise
    except Exception as e:  # noqa: BLE001 - reported to staff or the model as McpCallError
        raise _as_call_error(e) from e


async def test_connection(ref: ServerRef) -> dict:
    """Connect and list tools. Returns {server_name, server_version, tool_count}."""

    async def work(session: ClientSession, init) -> dict:
        info = getattr(init, "server_info", None)
        tools = await session.list_tools()
        return {
            "server_name": getattr(info, "name", None),
            "server_version": getattr(info, "version", None),
            "tool_count": len(tools.tools),
        }

    return await _run(ref, work)


async def discover(ref: ServerRef) -> list[dict]:
    """The tools the server offers (first page of up to a few hundred is plenty for a workspace)."""

    async def work(session: ClientSession, init) -> list[dict]:
        found, cursor = [], None
        for _ in range(5):
            page = await (session.list_tools(cursor=cursor) if cursor else session.list_tools())
            for tool in page.tools:
                annotations = tool.annotations
                found.append(
                    {
                        "name": tool.name,
                        "title": tool.title or (annotations.title if annotations else None),
                        "description": tool.description or "",
                        "input_schema": tool.input_schema or {"type": "object", "properties": {}},
                        "read_only": bool(annotations and annotations.read_only_hint),
                    }
                )
            cursor = getattr(page, "next_cursor", None)
            if not cursor:
                break
        return found

    return await _run(ref, work)


def _result_text(result, max_chars: int) -> tuple[str, bool]:
    """A tool result as text for the model: text blocks joined, other blocks named, structured
    content as JSON when there is no text. Returns (text, is_error)."""
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        kind = getattr(block, "type", "")
        if kind == "text":
            parts.append(block.text)
        else:
            parts.append(f"[{kind or 'content'} omitted]")
    structured = getattr(result, "structured_content", None)
    if structured is not None and not any(p for p in parts if not p.startswith("[")):
        parts.append(json.dumps(structured, ensure_ascii=False))
    text = "\n".join(parts).strip() or "(no content)"
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n[cut at {max_chars} characters]"
    return text, bool(getattr(result, "is_error", False))


async def call_tool(ref: ServerRef, remote_name: str, arguments: dict, *, max_chars: int) -> tuple[str, bool]:
    """Run one tool on the server. Returns (text, is_error); is_error means the tool itself failed."""

    async def work(session: ClientSession, init):
        return await session.call_tool(remote_name, arguments)

    return _result_text(await _run(ref, work), max_chars)


# ---------- naming and schemas ----------


def slugify(value: str, limit: int = 20) -> str:
    return ai_tools.slugify(value, limit, fallback="mcp")


def free_slug(name: str, taken: set[str]) -> str:
    """A server slug made from `name` that no other server of the workspace uses."""
    slug, n = slugify(name), 2
    while slug in taken:
        slug = f"{slugify(name, 17)}_{n}"
        n += 1
    return slug


def tool_name(server_slug: str, remote_name: str, taken: set[str]) -> str:
    """The AI-facing name `<server slug>_<tool>` (see ai.tools.unique_tool_name)."""
    return ai_tools.unique_tool_name(server_slug, remote_name, taken)


strict_compatible = ai_tools.strict_compatible


# ---------- tools for the agent ----------


def _handler(ref: ServerRef, remote_name: str, max_chars: int):
    async def run(ctx: ToolContext, args: dict) -> str:
        try:
            text, is_error = await call_tool(ref, remote_name, args, max_chars=max_chars)
        except McpCallError as e:
            if e.blocked:
                raise ToolError(ToolError.PERMISSION, "This tool's server address is not allowed.") from None
            if e.auth:
                if ref.auth_type == McpAuthType.OAUTH and ref.server_id:
                    await oauth.mark_sign_in_again(ref.tenant_id, ref.server_id)
                raise ToolError(
                    ToolError.PERMISSION,
                    "The server refused this workspace's sign-in. A team member needs to connect it again.",
                ) from None
            if e.transient:
                raise ToolError(ToolError.TRANSIENT, str(e), retryable=True) from None
            raise ToolError(ToolError.BUSINESS, str(e)) from None
        if is_error:
            raise ToolError(ToolError.BUSINESS, f"The tool reported an error: {text[:1000]}")
        return text

    return run


def as_agent_tool(tool: McpTool, server: McpServer) -> Tool:
    return Tool(
        name=tool.name,
        description=tool.description or tool.display_name,
        input_schema=tool.input_schema or {"type": "object", "properties": {}},
        handler=_handler(ServerRef.of(server), tool.remote_name, tool.max_result_chars),
        audiences=frozenset(u for u in tool.use_cases if u in USE_CASES),
        strict=tool.strict,
        source="mcp",
        read_only=tool.read_only,
    )


async def provide(db: AsyncSession) -> list[Tool]:
    """The workspace's published MCP tools (the session is bound to the workspace)."""
    rows = await db.execute(
        select(McpTool, McpServer).join(McpServer, McpServer.id == McpTool.server_id).where(McpTool.published.is_(True))
    )
    return [as_agent_tool(tool, server) for tool, server in rows.all()]


async def names(db: AsyncSession) -> set[str]:
    return set((await db.scalars(select(McpTool.name))).all())


register_tool_provider(provide)
register_tool_names(names)
