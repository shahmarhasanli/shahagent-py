"""DTOs shared by several MCP slices. Credentials, OAuth secrets and tokens never appear here: only
`has_credential` and `oauth_connected`."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.features.mcp_connectors.models import McpServer, McpTool


class McpToolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    server_id: str
    remote_name: str
    name: str  # what the AI sees
    display_name: str
    description: str
    input_schema: dict
    strict: bool
    read_only: bool
    published: bool
    use_cases: list[str]  # customer: customer chats; staff: suggested replies
    max_result_chars: int


class DiscoveredToolOut(BaseModel):
    name: str
    title: str | None = None
    description: str = ""
    input_schema: dict = {}
    read_only: bool = False
    imported: bool = False


class McpServerOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    url: str
    transport: str
    auth_type: str
    auth_header_name: str | None
    has_credential: bool
    catalog_provider_id: str | None = None  # connected from the catalog, e.g. "linear"
    oauth_connected: bool = False  # auth_type "oauth": signed in (tokens saved)
    oauth_client_id: str | None = None  # the OAuth client it signs in with (not secret)
    last_test_at: datetime | None
    last_error: str | None
    discovered_at: datetime | None
    created_at: datetime
    tool_count: int = 0  # imported
    published_count: int = 0

    @classmethod
    def of(cls, server: McpServer, tools: list[McpTool]) -> "McpServerOut":
        return cls(
            id=server.id,
            slug=server.slug,
            name=server.name,
            description=server.description,
            url=server.url,
            transport=server.transport,
            auth_type=server.auth_type,
            auth_header_name=server.auth_header_name,
            has_credential=bool(server.credential),
            catalog_provider_id=server.catalog_provider_id,
            oauth_connected=bool(server.oauth_tokens),
            oauth_client_id=server.oauth_client_id,
            last_test_at=server.last_test_at,
            last_error=server.last_error,
            discovered_at=server.discovered_at,
            created_at=server.created_at,
            tool_count=len(tools),
            published_count=sum(1 for t in tools if t.published),
        )


class McpServerDetailOut(McpServerOut):
    discovered: list[DiscoveredToolOut] = []
    tools: list[McpToolOut] = []

    @classmethod
    def detail(cls, server: McpServer, tools: list[McpTool]) -> "McpServerDetailOut":
        imported = {t.remote_name for t in tools}
        return cls(
            **McpServerOut.of(server, tools).model_dump(),
            discovered=[DiscoveredToolOut(**d, imported=d["name"] in imported) for d in server.discovered or []],
            tools=[McpToolOut.model_validate(t) for t in tools],
        )


class SignInOut(BaseModel):
    """What connecting or signing in did, or what it needs next."""

    server_id: str | None = None
    connected: bool = False
    authorize_url: str | None = None  # open it in the browser to sign in with the vendor
    needs_access_token: bool = False  # sign-in isn't possible here: paste a token instead
    needs_oauth_client: bool = False  # no automatic registration: paste a client set up with redirect_uri
    redirect_uri: str | None = None
    error: str | None = None

    @classmethod
    def of(cls, server_id: str | None, sign_in) -> "SignInOut":
        """From an oauth.SignIn."""
        from app.features.mcp_connectors import oauth

        return cls(
            server_id=server_id,
            authorize_url=sign_in.authorize_url,
            needs_oauth_client=sign_in.needs_client,
            redirect_uri=oauth.redirect_uri() if sign_in.needs_client else None,
            error=sign_in.error,
        )
