"""Shared by the subagent slices: permission guards, the loader, the tool catalog and save checks."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import requires
from app.features.ai import service as ai_service
from app.features.ai.models import AiToolRule
from app.features.ai.tools import CUSTOMER, STAFF, SUBAGENT, Tool, all_tools
from app.features.roles import service as roles
from app.features.roles.models import ResourceType
from app.features.subagents import service
from app.features.subagents.models import ArgumentMode, Subagent
from app.features.subagents.schemas import ParameterIn, SubagentOut

SubagentsReaderCtx = requires("subagents.read")
SubagentsManagerCtx = requires("subagents.manage")

_USE_CASE_LABELS = {CUSTOMER: "customer chats", STAFF: "suggested replies"}


async def get_subagent_or_404(db: AsyncSession, subagent_id: str) -> Subagent:
    sub = await db.get(Subagent, subagent_id)
    if sub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Subagent not found")
    return sub


async def assignable_tools(db: AsyncSession) -> dict[str, Tool]:
    """Tools a subagent may use: built-in tools and the workspace's published MCP and API tools.
    Never a subagent (no nesting)."""
    return {name: t for name, t in (await all_tools(db)).items() if t.source != SUBAGENT}


async def owners(db: AsyncSession) -> dict[str, Subagent]:
    """Tool name -> the subagent that has it (a tool belongs to at most one)."""
    out: dict[str, Subagent] = {}
    for sub in (await db.scalars(select(Subagent).order_by(Subagent.created_at))).all():
        for name in sub.tool_names or []:
            out.setdefault(name, sub)
    return out


async def subagent_names(db: AsyncSession) -> set[str]:
    return await service.names(db)


async def check_tools(db: AsyncSession, tool_names: list[str], subagent_id: str | None) -> tuple[list[str], bool]:
    """The tool list without duplicates, and whether every tool only reads. 422 for an unknown tool,
    a subagent, or a tool another subagent already has."""
    names = list(dict.fromkeys(tool_names))
    tools = await assignable_tools(db)
    nested = sorted(set(names) & await subagent_names(db))
    if nested:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"A subagent can't use another subagent: {', '.join(nested)}"
        )
    unknown = sorted(n for n in names if n not in tools)
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unknown or unpublished tools: {', '.join(unknown)}",
        )
    taken = {n: s for n, s in (await owners(db)).items() if s.id != subagent_id}
    clashes = [f"{n} ({taken[n].display_name})" for n in names if n in taken]
    if clashes:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"A tool can belong to one subagent only. Already assigned: {', '.join(clashes)}",
        )
    return names, all(tools[n].read_only for n in names)


def check_model(provider: str | None, model: str | None) -> None:
    if not provider and not model:
        return
    try:
        ai_service.model_choice(provider, model)
    except ai_service.ModelChoiceError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None


def check_arguments(mode: str, parameters: list[ParameterIn]) -> list[dict]:
    params = [p.model_dump() for p in parameters]
    names = [p["name"] for p in params]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Parameter names must be unique: {', '.join(duplicates)}"
        )
    if mode == ArgumentMode.STRUCTURED and not params:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Structured arguments need at least one parameter")
    return params


def warnings(sub: Subagent, tools: dict[str, Tool]) -> list[str]:
    """Problems that don't stop saving: tools that are gone or unpublished, and tools that won't work
    in a chosen use case (a staff tool in customer chats)."""
    out = []
    for name in sub.tool_names or []:
        tool = tools.get(name)
        if tool is None:
            out.append(f"{name} is no longer available (deleted or unpublished), so the subagent can't use it.")
            continue
        for use_case in sub.use_cases or []:
            if use_case not in tool.audiences:
                out.append(f"{name} isn't enabled for {_USE_CASE_LABELS[use_case]}, so it won't run there.")
    if not sub.tool_names:
        out.append("The subagent has no tools, so it can only answer from its instructions.")
    return out


async def to_out(db: AsyncSession, sub: Subagent, tools: dict[str, Tool] | None = None) -> SubagentOut:
    tools = tools if tools is not None else await assignable_tools(db)
    return SubagentOut.model_validate(sub).model_copy(update={"warnings": warnings(sub, tools)})


async def forget(db: AsyncSession, name: str) -> None:
    """Drop the access rule and grants of a deleted subagent's tool name, so a later tool with the
    same name starts open."""
    await roles.delete_grants(db, ResourceType.AI_TOOL, name)
    rule = await db.scalar(select(AiToolRule).where(AiToolRule.tool_name == name))
    if rule is not None:
        await db.delete(rule)
