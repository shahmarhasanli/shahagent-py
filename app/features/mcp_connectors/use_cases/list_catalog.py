"""GET /tools/mcp-catalog: the popular hosted MCP servers a workspace can connect in one step, with
the server already connected for each, if any."""

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.config import get_settings
from app.core.deps import DB
from app.features.mcp_connectors import catalog
from app.features.mcp_connectors.dependencies import ToolsReaderCtx
from app.features.mcp_connectors.models import McpServer

router = APIRouter()


class CatalogFieldOut(BaseModel):
    name: str
    placeholder: str
    allowed_values: list[str]


class CatalogProviderOut(BaseModel):
    id: str
    name: str
    description: str
    endpoint_template: str
    supports_access_token: bool  # a personal access token works instead of sign-in
    # This deployment's own OAuth app signs in (no client to set up): "one-click sign-in".
    platform_sign_in_available: bool = False
    fields: list[CatalogFieldOut]
    server_id: str | None = None  # this workspace's server for the provider
    connected: bool = False  # that server is signed in (or has a token) and its last check worked


@router.get("", response_model=list[CatalogProviderOut])
async def list_catalog(ctx: ToolsReaderCtx, db: DB):
    servers = (await db.scalars(select(McpServer).where(McpServer.catalog_provider_id.is_not(None)))).all()
    by_provider = {s.catalog_provider_id: s for s in servers}
    platform_apps = get_settings().mcp_oauth_platform_clients
    out = []
    for p in catalog.PROVIDERS:
        server = by_provider.get(p.id)
        out.append(
            CatalogProviderOut(
                id=p.id,
                name=p.name,
                description=p.description,
                endpoint_template=p.endpoint_template,
                supports_access_token=p.supports_access_token,
                platform_sign_in_available=bool(
                    p.platform_client and platform_apps.get(p.platform_client, {}).get("client_id")
                ),
                fields=[
                    CatalogFieldOut(name=f.name, placeholder=f.placeholder, allowed_values=list(f.allowed_values))
                    for f in p.fields
                ],
                server_id=server.id if server else None,
                connected=bool(server and (server.credential or server.oauth_tokens) and not server.last_error),
            )
        )
    return out
