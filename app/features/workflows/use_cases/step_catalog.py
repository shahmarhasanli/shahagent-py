"""GET /workflows/step-catalog: the tools a step can use (built-in, MCP and API tools, subagents),
with each one's input schema and whether the caller may use it (a run acts as whoever starts it).
Customer-only tools are left out: a workflow run always acts as a team member, so they never run."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB
from app.features.ai.tools import STAFF, Actor, all_tools, blocked_by_rules
from app.features.workflows.dependencies import WorkflowsReaderCtx

router = APIRouter()


class StepToolOut(BaseModel):
    name: str
    description: str
    source: str  # builtin | mcp | api | subagent
    read_only: bool
    input_schema: dict
    usable: bool  # the caller holds what it needs and no tool rule keeps it from them


@router.get("/step-catalog", response_model=list[StepToolOut])
async def step_catalog(ctx: WorkflowsReaderCtx, db: DB):
    actor = Actor.from_ctx(ctx)
    blocked = await blocked_by_rules(db, actor)
    return [
        StepToolOut(
            name=t.name,
            description=t.description,
            source=t.source,
            read_only=t.read_only,
            input_schema=t.input_schema,
            usable=t.usable_by(actor) and t.name not in blocked,
        )
        for t in (await all_tools(db)).values()
        if STAFF in t.audiences
    ]
