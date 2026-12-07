"""Shared by the MCP slices: permission guards, loaders and input checks."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import outbound, secrets
from app.core.deps import requires
from app.features.ai.models import AiToolRule
from app.features.mcp_connectors.models import McpAuthType, McpServer, McpTool
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

ToolsReaderCtx = requires("tools.read")
ToolsManagerCtx = requires("tools.manage")


async def get_server_or_404(db: AsyncSession, server_id: str) -> McpServer:
    server = await db.get(McpServer, server_id)
    if server is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not found")
    return server


async def get_tool_or_404(db: AsyncSession, tool_id: str) -> McpTool:
    tool = await db.get(McpTool, tool_id)
    if tool is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP tool not found")
    return tool


async def server_tools(db: AsyncSession, server_id: str) -> list[McpTool]:
    return list((await db.scalars(select(McpTool).where(McpTool.server_id == server_id).order_by(McpTool.name))).all())


async def check_endpoint(url: str) -> None:
    """422 unless the URL is one this server may call (https, public address)."""
    try:
        await outbound.check_url(url)
    except (outbound.BlockedDestination, outbound.OutboundError) as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None


def check_auth(auth_type: str, header_name: str | None, has_credential: bool) -> None:
    if auth_type == McpAuthType.API_KEY and not (header_name or "").strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "API key auth needs a header name")
    if auth_type != McpAuthType.NONE and not has_credential:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "This authentication needs a credential")


def encrypt_credential(value: str) -> str:
    if not secrets.available():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Credentials can't be saved: SECRETS_ENCRYPTION_KEY is not set"
        )
    return secrets.encrypt(value)


async def forget_tools(db: AsyncSession, names: list[str]) -> None:
    """Drop the access rules and grants of deleted tools, so a later tool with the same name starts
    open."""
    for name in names:
        await roles.delete_grants(db, ResourceType.AI_TOOL, name)
        rule = await db.scalar(select(AiToolRule).where(AiToolRule.tool_name == name))
        if rule is not None:
            await db.delete(rule)
