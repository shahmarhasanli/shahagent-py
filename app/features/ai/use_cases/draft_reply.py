"""POST /ai/conversations/{id}/draft: Claude drafts the next message for the team member to edit and
send (ai.draft and conversations.read). Nothing is posted.

The draft acts as the member: it is offered only the AI tools they may use, and knowledge search
reads what they may read, staff-only and restricted documents included. `sources` lists the
documents it used, with their visibility, so the member can check staff-only content before
sending. Counts against the monthly AI token limit (409 when it is spent); recorded as a run with
purpose `draft`.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.core.tenancy import tenant_session
from app.features.ai import agent
from app.features.ai.dependencies import AiDrafterCtx
from app.features.ai.tools import Actor
from app.features.conversations.dependencies import ConversationReaderCtx, get_conversation_or_404
from app.features.knowledge.models import KnowledgeDocument

router = APIRouter()


class DraftRequest(BaseModel):
    instruction: str | None = Field(None, max_length=1000)  # e.g. "offer Saturday 10:00"


class DraftSource(BaseModel):
    document_id: str
    title: str
    visibility: str  # internal sources are staff only: check before sending
    access_restricted: bool = False


class DraftOut(BaseModel):
    draft: str
    status: str  # the run's status: completed | refused | error
    sources: list[DraftSource]
    run_id: str


@router.post("/conversations/{conversation_id}/draft", response_model=DraftOut)
async def draft_reply(
    conversation_id: str,
    ctx: AiDrafterCtx,
    _reader: ConversationReaderCtx,
    db: DB,
    body: DraftRequest | None = None,
):
    await get_conversation_or_404(db, conversation_id)
    await db.close()  # no connection held while Claude writes
    try:
        text, run, found = await agent.draft_reply(
            ctx.tenant_id, conversation_id, Actor.from_ctx(ctx), (body or DraftRequest()).instruction
        )
    except agent.DraftBudgetExceeded:
        raise HTTPException(status.HTTP_409_CONFLICT, "The monthly AI token limit is used up") from None
    except agent.NothingToDraft as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    sources: list[DraftSource] = []
    if found:
        async with tenant_session(ctx.tenant_id) as session:
            docs = (await session.scalars(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(list(found))))).all()
        sources = [
            DraftSource(document_id=d.id, title=d.title, visibility=d.visibility, access_restricted=d.access_restricted)
            for d in docs
        ]
    return DraftOut(draft=text, status=run.status, sources=sources, run_id=run.id)
