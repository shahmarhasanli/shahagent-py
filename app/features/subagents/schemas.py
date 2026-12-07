"""DTOs shared by several subagent slices."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ParameterIn(BaseModel):
    """A named input the main AI fills in (structured argument mode)."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    description: str = Field(default="", max_length=1000)
    required: bool = True


class SubagentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str  # the tool name the main AI sees
    display_name: str
    description: str
    instructions: str
    tool_names: list[str]
    argument_mode: str  # forward | structured
    parameters: list[dict]
    provider: str | None  # null: the workspace's
    model: str | None  # null: the workspace's
    effort: str | None
    max_tool_calls: int
    max_output_tokens: int | None
    timeout_s: int
    read_only: bool
    published: bool
    use_cases: list[str]  # customer: customer chats; staff: suggested replies
    created_at: datetime
    updated_at: datetime
    # Problems that don't stop saving: a tool that won't work in a chosen use case, a missing tool.
    warnings: list[str] = []
