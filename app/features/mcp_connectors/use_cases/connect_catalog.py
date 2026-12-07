"""POST /tools/mcp-catalog/{provider_id}/connect: connect a catalog server. With an access token
(for providers that accept one) it is saved and the server's tools are discovered at once.
Otherwise it starts the vendor's OAuth sign-in and answers the authorize URL to open, or what it
needs first (an OAuth client from the vendor's console, or a token when sign-in isn't possible). A
provider connected before is updated, not added again."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.db import new_id
from app.features.mcp_connectors import catalog, oauth, service
from app.features.mcp_connectors.dependencies import (
    ToolsManagerCtx,
    check_endpoint,
    encrypt_credential,
    refresh_discovery,
)
from app.features.mcp_connectors.models import McpAuthType, McpServer
from app.features.mcp_connectors.schemas import SignInOut

router = APIRouter()


class CatalogConnectIn(BaseModel):
    fields: dict[str, str | None] = Field(default_factory=dict)  # e.g. {"shop": "my-store"}
    access_token: str | None = Field(default=None, max_length=4000)  # write-only
    # A client from the vendor's console, when the vendor has no automatic registration.
    oauth_client_id: str | None = Field(default=None, max_length=500)
    oauth_client_secret: str | None = Field(default=None, max_length=4000)  # write-only


async def _server_for(db, provider: catalog.Provider) -> tuple[McpServer, bool]:
    """The workspace's server for the provider, or a new one not yet added. (server, is_new)"""
    server = await db.scalar(select(McpServer).where(McpServer.catalog_provider_id == provider.id))
    if server is not None:
        return server, False
    taken = set((await db.scalars(select(McpServer.slug))).all())
    server = McpServer(
        id=new_id(),
        slug=service.free_slug(provider.id, taken),
        name=provider.name,
        description=provider.description,
        catalog_provider_id=provider.id,
        auth_type=McpAuthType.OAUTH,
        discovered=[],
    )
    return server, True


@router.post("/{provider_id}/connect", response_model=SignInOut)
async def connect_catalog(provider_id: str, body: CatalogConnectIn, ctx: ToolsManagerCtx, db: DB):
    provider = catalog.find(provider_id)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown catalog provider")
    try:
        url = catalog.endpoint_url(provider, body.fields)
    except catalog.CatalogFieldError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    token = (body.access_token or "").strip()
    if token and not provider.supports_access_token:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"{provider.name} doesn't accept a personal access token"
        )
    await check_endpoint(url)
    server, is_new = await _server_for(db, provider)

    if token:
        server.url = url
        server.auth_type, server.auth_header_name = McpAuthType.BEARER, None
        server.credential = encrypt_credential(token)
        server.oauth_tokens = server.oauth_pending = None
        if is_new:
            db.add(server)
        await db.flush()
        error = await refresh_discovery(db, server)
        return SignInOut(server_id=server.id, connected=error is None, error=error)

    if is_new:
        server.url = url
    result = await oauth.start_sign_in(
        db,
        server,
        ctx.tenant_id,
        client_id=(body.oauth_client_id or "").strip() or None,
        client_secret=(body.oauth_client_secret or "").strip() or None,
        platform=provider.platform_client,
        url=url,
    )
    if result.error and provider.supports_access_token:
        # Sign-in can't start (no OAuth details): this vendor takes a token instead, as in BE.
        return SignInOut(server_id=None if is_new else server.id, needs_access_token=True, error=result.error)
    if result.error or result.needs_client:
        return SignInOut.of(None if is_new else server.id, result)
    server.credential = None
    if is_new:
        db.add(server)
    await db.commit()
    if result.connected_without_auth:
        error = await refresh_discovery(db, server)
        return SignInOut(server_id=server.id, connected=error is None, error=error)
    return SignInOut.of(server.id, result)
