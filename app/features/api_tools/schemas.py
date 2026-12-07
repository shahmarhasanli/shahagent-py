"""DTOs shared by several API tool slices. Credentials never appear here: only `has_credential`."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.features.api_tools.models import ApiConnection, ApiTool


class ParameterIn(BaseModel):
    """One input of an API tool and where it goes in the request."""

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")  # also the property name the AI fills in
    location: Literal["path", "query", "header", "body"]
    type: Literal["string", "integer", "number", "boolean", "array", "object"] = "string"
    description: str = Field(default="", max_length=1000)
    required: bool = False
    enum: list[str] | None = Field(default=None, max_length=100)  # strings only


class ApiToolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    connection_id: str
    name: str  # what the AI sees
    display_name: str
    description: str
    method: str
    path: str
    parameters: list[dict]
    input_schema: dict
    strict: bool
    read_only: bool
    published: bool
    use_cases: list[str]  # customer: customer chats; staff: suggested replies
    timeout_s: int
    max_result_chars: int


class ApiConnectionOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    base_url: str
    default_headers: dict[str, str]
    auth_type: str
    auth_header_name: str | None
    has_credential: bool
    last_test_at: datetime | None
    last_error: str | None
    created_at: datetime
    tool_count: int = 0
    published_count: int = 0

    @classmethod
    def of(cls, c: ApiConnection, tools: list[ApiTool]) -> "ApiConnectionOut":
        return cls(
            id=c.id,
            slug=c.slug,
            name=c.name,
            description=c.description,
            base_url=c.base_url,
            default_headers=c.default_headers or {},
            auth_type=c.auth_type,
            auth_header_name=c.auth_header_name,
            has_credential=bool(c.credential),
            last_test_at=c.last_test_at,
            last_error=c.last_error,
            created_at=c.created_at,
            tool_count=len(tools),
            published_count=sum(1 for t in tools if t.published),
        )


class ApiConnectionDetailOut(ApiConnectionOut):
    tools: list[ApiToolOut] = []

    @classmethod
    def detail(cls, c: ApiConnection, tools: list[ApiTool]) -> "ApiConnectionDetailOut":
        return cls(**ApiConnectionOut.of(c, tools).model_dump(), tools=[ApiToolOut.model_validate(t) for t in tools])


class SpecSource(BaseModel):
    """Where an OpenAPI spec comes from: pasted or uploaded text, or a URL this server fetches."""

    spec: str | None = Field(default=None, max_length=2_000_000)  # JSON or YAML
    url: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _one_source(self) -> "SpecSource":
        if bool((self.spec or "").strip()) == bool((self.url or "").strip()):
            raise ValueError("Give either the spec text or its URL")
        return self
