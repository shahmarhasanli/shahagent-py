from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class McpAuthType:
    NONE = "none"
    BEARER = "bearer"  # Authorization: Bearer <credential>
    API_KEY = "api_key"  # <auth_header_name>: <credential>
    BASIC = "basic"  # Authorization: Basic base64(<credential>), credential is "user:password"
    OAUTH = "oauth"  # MCP OAuth sign-in: Authorization: Bearer <access token>, refreshed (oauth.py)

    ALL = (NONE, BEARER, API_KEY, BASIC, OAUTH)


class McpServer(TenantOwned, Base):
    """A remote MCP server (Streamable HTTP) a workspace connected."""

    __tablename__ = "mcp_servers"
    __table_args__ = (UniqueConstraint("tenant_id", "slug", name="uq_mcp_servers_tenant_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(20))  # prefix of its tools' names, e.g. "crm"
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(String(500))
    transport: Mapped[str] = mapped_column(String(30), default="streamable_http")
    auth_type: Mapped[str] = mapped_column(String(20), default=McpAuthType.NONE)
    auth_header_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    credential: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted (app.core.secrets)
    # Set when connected from the catalog (catalog.py), e.g. "linear"; None for a custom server.
    catalog_provider_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # MCP OAuth (auth_type "oauth", see oauth.py). `oauth` holds the endpoints found at discovery
    # {issuer, authorization_endpoint, token_endpoint, resource, scope, token_auth, client_source};
    # the client secret, tokens {access_token, refresh_token, expires_at} and a sign-in in progress
    # {verifier, nonce} are encrypted JSON.
    oauth_client_id: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oauth_client_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    oauth_tokens: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_pending: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The tools the server listed at the last discovery: [{name, title, description, input_schema,
    # read_only}]. Importing one creates an McpTool.
    discovered: Mapped[list] = mapped_column(JSON, default=list)
    discovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)  # None: the last test or discovery worked
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class McpTool(TenantOwned, Base):
    """One tool imported from an MCP server. Offered to the AI once published, in the use cases it is
    enabled for (`use_cases`: customer = customer chats, staff = suggested replies)."""

    __tablename__ = "mcp_tools"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_mcp_tools_tenant_name"),
        UniqueConstraint("server_id", "remote_name", name="uq_mcp_tools_server_remote"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id", ondelete="CASCADE"), index=True)
    remote_name: Mapped[str] = mapped_column(String(200))  # the tool's name on the server
    # The name the AI sees: unique in the workspace, at most 36 characters so access rules can
    # reference it (access_grants.resource_id).
    name: Mapped[str] = mapped_column(String(36))
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    input_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    strict: Mapped[bool] = mapped_column(Boolean, default=False)
    read_only: Mapped[bool] = mapped_column(Boolean, default=False)  # the server marked it readOnlyHint
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    use_cases: Mapped[list] = mapped_column(JSON, default=list)
    max_result_chars: Mapped[int] = mapped_column(Integer, default=8000)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
