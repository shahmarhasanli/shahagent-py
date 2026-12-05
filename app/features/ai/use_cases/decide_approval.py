"""POST /ai/runs/{run_id}/approval: approve or decline a refund the AI paused for (refunds.approve).

A customer reply that met a refund above AI_REFUND_AUTO_LIMIT waits with status
`awaiting_approval`. The decision resumes it: an approved refund is filed, and the AI tells the
customer either way (its reply is returned). 404 for an unknown run or another workspace's, 409
when it was already decided or the approval expired (the conversation then goes to a human).
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai import agent
from app.features.ai.dependencies import RefundApproverCtx
from app.features.conversations.schemas import MessageOut

router = APIRouter()


class ApprovalDecision(BaseModel):
    approve: bool
    note: str | None = Field(None, max_length=1000)  # passed on to the AI, e.g. "approve 120, not 150"


class ApprovalResult(BaseModel):
    run_id: str
    status: str  # completed, or error / refused when the AI couldn't reply
    reply: MessageOut | None


@router.post("/runs/{run_id}/approval", response_model=ApprovalResult)
async def decide_approval(run_id: str, body: ApprovalDecision, ctx: RefundApproverCtx, db: DB):
    by_user_id, by_name = ctx.user.id, ctx.user.full_name or ctx.user.email
    await db.close()  # the agent opens its own short sessions; none stays open while it generates
    try:
        run, reply = await agent.decide_refund(
            ctx.tenant_id,
            run_id,
            approve=body.approve,
            note=(body.note or "").strip() or None,
            by_user_id=by_user_id,
            by_name=by_name,
        )
    except agent.ApprovalNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found") from None
    except agent.ApprovalNotPending as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    return ApprovalResult(run_id=run.id, status=run.status, reply=reply)
