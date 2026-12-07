from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class ApiAuthType:
    NONE = "none"
    BEARER = "bearer"  # Authorization: Bearer <credential>
    API_KEY = "api_key"  # <auth_header_name>: <credential>
    BASIC = "basic"  # Authorization: Basic base64(<credential>), credential is "user:password"

    ALL = (NONE, BEARER, API_KEY, BASIC)


class ParamLocation:
    PATH = "path"
    QUERY = "query"
    HEADER = "header"
    BODY = "body"  # a property of the JSON body

    ALL = (PATH, QUERY, HEADER, BODY)


class ApiConnection(TenantOwned, Base):
    """A REST API a workspace connected: base URL, headers sent on every call, authentication."""

    __tablename__ = "api_connections"
    __table_args__ = (UniqueConstraint("tenant_id", "slug", name="uq_api_connections_tenant_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(20))  # prefix of its tools' names, e.g. "crm"
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    base_url: Mapped[str] = mapped_column(String(500))
    default_headers: Mapped[dict] = mapped_column(JSON, default=dict)  # name -> value (not secret)
    auth_type: Mapped[str] = mapped_column(String(20), default=ApiAuthType.NONE)
    auth_header_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    credential: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted (app.core.secrets)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)  # None: the last test worked
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ApiTool(TenantOwned, Base):
    """One HTTP operation the AI may call: `method` + `path` on its connection, with `parameters`
    [{name, location, type, description, required, enum}] that become the tool's input schema.
    Offered once published, in its `use_cases` (customer = customer chats, staff = suggested replies)."""

    __tablename__ = "api_tools"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_api_tools_tenant_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    connection_id: Mapped[str] = mapped_column(ForeignKey("api_connections.id", ondelete="CASCADE"), index=True)
    # The name the AI sees: unique in the workspace, at most 36 characters (access rules).
    name: Mapped[str] = mapped_column(String(36))
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(500))  # e.g. /orders/{order_id}
    parameters: Mapped[list] = mapped_column(JSON, default=list)
    input_schema: Mapped[dict] = mapped_column(JSON, default=dict)  # generated from parameters
    strict: Mapped[bool] = mapped_column(Boolean, default=True)
    read_only: Mapped[bool] = mapped_column(Boolean, default=True)  # GET
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    use_cases: Mapped[list] = mapped_column(JSON, default=list)
    timeout_s: Mapped[int] = mapped_column(Integer, default=20)
    max_result_chars: Mapped[int] = mapped_column(Integer, default=8000)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
