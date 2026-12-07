"""DTOs shared by several MCP slices. Credentials never appear here: only `has_credential`."""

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
