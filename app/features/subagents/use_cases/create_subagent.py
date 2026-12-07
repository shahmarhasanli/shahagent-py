"""POST /subagents: create a subagent. Its tool name (agent_<name>) is fixed here. New subagents are
unpublished and enabled for suggested replies only, so nothing reaches customers without a choice."""

from typing import Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.tools import taken_tool_names
from app.features.subagents import service
from app.features.subagents.dependencies import (
    SubagentsManagerCtx,
    check_arguments,
    check_model,
    check_tools,
    to_out,
)
from app.features.subagents.models import Subagent
from app.features.subagents.schemas import ParameterIn, SubagentOut

router = APIRouter()


class SubagentIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=28)  # the tool name's part after agent_
    description: str = Field(default="", max_length=4000)
    instructions: str = Field(default="", max_length=20_000)
    tool_names: list[str] = Field(default_factory=list, max_length=30)
    argument_mode: Literal["forward", "structured"] = "forward"
    parameters: list[ParameterIn] = Field(default_factory=list, max_length=20)
    provider: str | None = Field(default=None, max_length=20)
    model: str | None = Field(default=None, max_length=100)
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max)$")
    max_tool_calls: int = Field(default=6, ge=1, le=20)
    max_output_tokens: int | None = Field(default=None, ge=256, le=32_000)
    timeout_s: int = Field(default=60, ge=5, le=300)
    published: bool = False
    use_cases: list[Literal["customer", "staff"]] = Field(default_factory=lambda: ["staff"])


@router.post("", response_model=SubagentOut, status_code=status.HTTP_201_CREATED)
async def create_subagent(body: SubagentIn, ctx: SubagentsManagerCtx, db: DB):
    tool_names, read_only = await check_tools(db, body.tool_names, None)
    parameters = check_arguments(body.argument_mode, body.parameters)
    check_model(body.provider, body.model)
    name = service.tool_name(body.name or body.display_name, await taken_tool_names(db))
    sub = Subagent(
        name=name,
        display_name=body.display_name.strip(),
        description=body.description.strip(),
        instructions=body.instructions.strip(),
        tool_names=tool_names,
        argument_mode=body.argument_mode,
        parameters=parameters,
        provider=body.provider or None,
        model=body.model or None,
        effort=body.effort,
        max_tool_calls=body.max_tool_calls,
        max_output_tokens=body.max_output_tokens,
        timeout_s=body.timeout_s,
        read_only=read_only,
        published=body.published,
        use_cases=sorted(set(body.use_cases)),
    )
    db.add(sub)
    await db.commit()
    await db.refresh(sub)
    return await to_out(db, sub)
