"""PATCH /tools/mcp-servers/{id}: change a server's name, endpoint or authentication. A credential
left out is kept; `clear_credential` removes it. A new endpoint or auth type drops the OAuth sign-in."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.mcp_connectors.dependencies import (
    ToolsManagerCtx,
    check_auth,
    check_endpoint,
    encrypt_credential,
    forget_sign_in,
    get_server_or_404,
    server_tools,
)
from app.features.mcp_connectors.schemas import McpServerOut

router = APIRouter()


class McpServerPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    url: str | None = Field(default=None, min_length=8, max_length=500)
    auth_type: Literal["none", "bearer", "api_key", "basic", "oauth"] | None = None
    auth_header_name: str | None = Field(default=None, max_length=100)
    credential: str | None = Field(default=None, max_length=4000)  # write-only
    clear_credential: bool = False


@router.patch("/{server_id}", response_model=McpServerOut)
async def update_server(server_id: str, body: McpServerPatch, ctx: ToolsManagerCtx, db: DB):
    server = await get_server_or_404(db, server_id)
    if body.url is not None and body.url.strip() != server.url:
        await check_endpoint(body.url)
        server.url = body.url.strip()
        server.discovered, server.discovered_at, server.last_error = [], None, None
        forget_sign_in(server, keep_client=False)  # another server: its tokens and client don't apply
    if body.name is not None:
        server.name = body.name.strip()
    if body.description is not None:
        server.description = body.description
    if body.auth_type is not None and body.auth_type != server.auth_type:
        if server.auth_type == "oauth":
            forget_sign_in(server)
        server.auth_type = body.auth_type
    if "auth_header_name" in body.model_fields_set:
        server.auth_header_name = (body.auth_header_name or "").strip() or None
    if body.clear_credential:
        server.credential = None
    if body.credential:
        server.credential = encrypt_credential(body.credential)
    check_auth(server.auth_type, server.auth_header_name, bool(server.credential))
    await db.commit()
    await db.refresh(server)
    return McpServerOut.of(server, await server_tools(db, server_id))
