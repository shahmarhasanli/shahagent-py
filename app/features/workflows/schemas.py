"""DTOs shared by several workflow slices."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

FIELD_NAME = r"^[a-z][a-z0-9_]{0,39}$"
STEP_KEY = r"^[a-z][a-z0-9_]{0,29}$"


class InputField(BaseModel):
    """One input a workflow takes (`{{input.<name>}}`)."""

    name: str = Field(pattern=FIELD_NAME)
    type: Literal["string", "number", "integer", "boolean", "object"] = "string"
    required: bool = True
    description: str = Field(default="", max_length=1000)


class OutputField(BaseModel):
    """One field of an AI step's JSON result (`{{steps.<key>.output.<name>}}`)."""

    name: str = Field(pattern=FIELD_NAME)
    type: Literal["string", "number", "integer", "boolean", "list"] = "string"  # list: of strings
    required: bool = True
    description: str = Field(default="", max_length=1000)


class Condition(BaseModel):
    """Run the step only if `value` (a template) compares as `op` says."""

    value: str = Field(min_length=1, max_length=500)
    op: Literal["equals", "not_equals", "contains", "is_empty", "is_not_empty"] = "is_not_empty"
    compare: str = Field(default="", max_length=500)


class _StepBase(BaseModel):
    key: str = Field(pattern=STEP_KEY)  # how later steps refer to it: {{steps.<key>.output}}
    name: str = Field(default="", max_length=200)
    condition: Condition | None = None
    on_error: Literal["stop", "continue"] = "stop"


class AiStepIn(_StepBase):
    kind: Literal["ai"]
    instructions: str = Field(default="", max_length=20_000)
    prompt: str = Field(min_length=1, max_length=20_000)
    tool_names: list[str] = Field(default_factory=list, max_length=30)  # tools and subagents
    provider: str | None = Field(default=None, max_length=20)  # null: the workspace's
    model: str | None = Field(default=None, max_length=100)
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max)$")
    max_tool_calls: int = Field(default=6, ge=1, le=20)
    output_fields: list[OutputField] = Field(default_factory=list, max_length=30)  # empty: text


class ToolStepIn(_StepBase):
    kind: Literal["tool"]
    tool_name: str = Field(min_length=1, max_length=100)  # a tool or a subagent
    arguments: dict[str, Any] = Field(default_factory=dict)  # values may be templates


StepIn = Annotated[AiStepIn | ToolStepIn, Field(discriminator="kind")]


class WorkflowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    name: str
    description: str
    input_fields: list[dict]
    steps: list[dict]
    output: str  # template; empty: the last step's output
    max_run_seconds: int
    is_active: bool
    created_at: datetime
    updated_at: datetime
    # Problems that don't stop saving: a tool the saver can't use, a tool that's gone.
    warnings: list[str] = []


class WorkflowRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_id: str | None
    workflow_name: str
    status: str  # queued | running | completed | failed | cancelled
    trigger: str  # manual | api
    started_by_user_id: str | None
    api_key_id: str | None = None  # set when an API key started it
    api_key_name: str | None = None
    input: dict
    output: Any = None
    error: str | None
    steps: list[dict]  # key, name, kind, status, output, error, ai_run_id, tool_calls, billed_tokens, duration_ms
    billed_tokens: int
    cancel_requested: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class PublicWorkflowOut(BaseModel):
    """A workflow as an API key sees it: what to call and what input it takes."""

    slug: str
    name: str
    description: str
    input_schema: dict  # JSON Schema of the run input


class PublicStepOut(BaseModel):
    key: str
    name: str
    status: str  # completed | failed | skipped
    error: str | None = None


class PublicRunOut(BaseModel):
    """A run as the API key that started it sees it. Internal details (tool calls, AI run ids, the
    definition) stay out."""

    id: str
    workflow: str | None  # the workflow's slug when the run started
    status: str  # queued | running | completed | failed | cancelled
    input: dict
    output: Any = None
    error: str | None
    steps: list[PublicStepOut]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


def public_run(run) -> PublicRunOut:
    """`run` is a WorkflowRun."""
    return PublicRunOut(
        id=run.id,
        workflow=(run.definition or {}).get("slug"),
        status=run.status,
        input=run.input or {},
        output=run.output,
        error=run.error,
        steps=[
            PublicStepOut(key=s["key"], name=s.get("name") or s["key"], status=s["status"], error=s.get("error"))
            for s in run.steps or []
        ],
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )
