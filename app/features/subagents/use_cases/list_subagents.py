"""GET /subagents: the workspace's subagents, with their warnings."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.subagents.dependencies import SubagentsReaderCtx, assignable_tools, to_out
from app.features.subagents.models import Subagent
from app.features.subagents.schemas import SubagentOut

router = APIRouter()


@router.get("", response_model=list[SubagentOut])
async def list_subagents(ctx: SubagentsReaderCtx, db: DB):
    subs = (await db.scalars(select(Subagent).order_by(Subagent.display_name))).all()
    tools = await assignable_tools(db)
    return [await to_out(db, sub, tools) for sub in subs]
