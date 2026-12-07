"""PATCH /subagents/{id}: change a subagent's setup, tools, arguments, model, limits, publishing or
use cases. Its tool name stays, so access rules keep applying. Applies to the next AI run."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.subagents.dependencies import (
    SubagentsManagerCtx,
    check_arguments,
    check_model,
    check_tools,
    get_subagent_or_404,
    to_out,
)
from app.features.subagents.schemas import ParameterIn, SubagentOut

router = APIRouter()


class SubagentPatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    instructions: str | None = Field(default=None, max_length=20_000)
    tool_names: list[str] | None = Field(default=None, max_length=30)
    argument_mode: Literal["forward", "structured"] | None = None
    parameters: list[ParameterIn] | None = Field(default=None, max_length=20)
    # provider, model, effort and max_output_tokens: send null to go back to the workspace's.
    provider: str | None = Field(default=None, max_length=20)
    model: str | None = Field(default=None, max_length=100)
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max)$")
    max_tool_calls: int | None = Field(default=None, ge=1, le=20)
    max_output_tokens: int | None = Field(default=None, ge=256, le=32_000)
    timeout_s: int | None = Field(default=None, ge=5, le=300)
    published: bool | None = None
    use_cases: list[Literal["customer", "staff"]] | None = None


@router.patch("/{subagent_id}", response_model=SubagentOut)
async def update_subagent(subagent_id: str, body: SubagentPatch, ctx: SubagentsManagerCtx, db: DB):
    sub = await get_subagent_or_404(db, subagent_id)
    sent = body.model_fields_set
    if "tool_names" in sent and body.tool_names is not None:
        sub.tool_names, sub.read_only = await check_tools(db, body.tool_names, sub.id)
    if {"argument_mode", "parameters"} & sent:
        mode = body.argument_mode or sub.argument_mode
        parameters = body.parameters
        if parameters is None:
            parameters = [ParameterIn(**p) for p in sub.parameters or []]
        sub.parameters, sub.argument_mode = check_arguments(mode, parameters), mode
    if {"provider", "model"} & sent:
        provider = (body.provider or None) if "provider" in sent else sub.provider
        model = (body.model or None) if "model" in sent else sub.model
        check_model(provider, model)
        sub.provider, sub.model = provider, model
    for field in ("effort", "max_output_tokens"):  # nullable: null means the default
        if field in sent:
            setattr(sub, field, getattr(body, field))
    for field in ("display_name", "description", "instructions"):
        value = getattr(body, field)
        if value is not None:
            setattr(sub, field, value.strip())
    for field in ("max_tool_calls", "timeout_s", "published"):
        value = getattr(body, field)
        if value is not None:
            setattr(sub, field, value)
    if body.use_cases is not None:
        sub.use_cases = sorted(set(body.use_cases))
    await db.commit()
    await db.refresh(sub)
    return await to_out(db, sub)
