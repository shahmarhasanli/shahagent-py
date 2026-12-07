"""POST /tools/mcp-servers/{id}/oauth/start: sign in to an OAuth MCP server (again). Returns the
vendor's authorize URL to open in the browser; the vendor sends the browser back to the public
callback, which saves the sign-in. Without automatic client registration the answer asks for an
OAuth client set up with `redirect_uri`."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.mcp_connectors import catalog, oauth
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, get_server_or_404, refresh_discovery
from app.features.mcp_connectors.schemas import SignInOut

router = APIRouter()


class SignInIn(BaseModel):
    client_id: str | None = Field(default=None, max_length=500)  # from the vendor's console
    client_secret: str | None = Field(default=None, max_length=4000)  # write-only


@router.post("/{server_id}/oauth/start", response_model=SignInOut)
async def start_oauth(server_id: str, ctx: ToolsManagerCtx, db: DB, body: SignInIn | None = None):
    server = await get_server_or_404(db, server_id)
    body = body or SignInIn()
    provider = catalog.find(server.catalog_provider_id) if server.catalog_provider_id else None
    result = await oauth.start_sign_in(
        db,
        server,
        ctx.tenant_id,
        client_id=(body.client_id or "").strip() or None,
        client_secret=(body.client_secret or "").strip() or None,
        platform=provider.platform_client if provider else None,
    )
    await db.commit()
    if result.connected_without_auth:
        error = await refresh_discovery(db, server)
        return SignInOut(server_id=server.id, connected=error is None, error=error)
    return SignInOut.of(server.id, result)
