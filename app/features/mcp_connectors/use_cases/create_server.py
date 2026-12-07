"""POST /tools/mcp-servers: connect a remote MCP server (Streamable HTTP) with its authentication."""

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.mcp_connectors import service
from app.features.mcp_connectors.dependencies import (
    ToolsManagerCtx,
    check_auth,
    check_endpoint,
    encrypt_credential,
)
from app.features.mcp_connectors.models import McpAuthType, McpServer
from app.features.mcp_connectors.schemas import McpServerOut

router = APIRouter()


class McpServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # Prefix of its tools' names ("crm" → crm_search_deals). Made from the name when left out.
    slug: str | None = Field(default=None, max_length=20, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    description: str = Field(default="", max_length=2000)
    url: str = Field(min_length=8, max_length=500)
    auth_type: Literal["none", "bearer", "api_key", "basic"] = McpAuthType.NONE
    auth_header_name: str | None = Field(default=None, max_length=100)
    credential: str | None = Field(default=None, max_length=4000)  # write-only


@router.post("", response_model=McpServerOut, status_code=status.HTTP_201_CREATED)
async def create_server(body: McpServerIn, ctx: ToolsManagerCtx, db: DB):
    await check_endpoint(body.url)
    check_auth(body.auth_type, body.auth_header_name, bool(body.credential))
    taken = set((await db.scalars(select(McpServer.slug))).all())
    if body.slug is not None and body.slug in taken:
        raise HTTPException(status.HTTP_409_CONFLICT, "Another MCP server already uses this slug")
    slug, n = body.slug or service.slugify(body.name), 2
    while slug in taken:
        slug = f"{service.slugify(body.name, 17)}_{n}"
        n += 1
    server = McpServer(
        slug=slug,
        name=body.name.strip(),
        description=body.description,
        url=body.url.strip(),
        auth_type=body.auth_type,
        auth_header_name=(body.auth_header_name or "").strip() or None,
        credential=encrypt_credential(body.credential) if body.credential else None,
    )
    db.add(server)
    await db.commit()
    await db.refresh(server)
    return McpServerOut.of(server, [])
