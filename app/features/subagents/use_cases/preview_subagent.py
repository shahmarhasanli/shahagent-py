"""POST /subagents/{id}/preview: run a subagent once as the caller, published or not, and show its
answer, findings, gaps and tool calls. Recorded as a run and counted against the AI limits like any
other. Its tools really run, so one that changes data changes it."""

import json

import jsonschema
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.tools import Actor, ToolContext, blocked_by_rules
from app.features.conversations.models import Conversation
from app.features.subagents import service
from app.features.subagents.dependencies import SubagentsManagerCtx, get_subagent_or_404

router = APIRouter()


class PreviewIn(BaseModel):
    arguments: dict = Field(default_factory=dict)
    # Run in this conversation (its contact, its history notes): needs conversations.read.
    conversation_id: str | None = None


class PreviewOut(BaseModel):
    ok: bool
    status: str  # completed | refused | error | timeout | budget_exceeded
    answer: str | None = None
    findings: list[dict] = []
    conflicts: list[str] = []
    gaps: list[str] = []
    error: str | None = None  # what the main AI would be told when it didn't complete
    partial_results: list[dict] = []  # tool results it got before it stopped
    tool_calls: list[dict] = []  # tool, input, ok, error
    run_id: str | None = None
    model: str | None = None
    billed_tokens: int = 0
    duration_ms: int = 0


@router.post("/{subagent_id}/preview", response_model=PreviewOut)
async def preview_subagent(subagent_id: str, body: PreviewIn, ctx: SubagentsManagerCtx, db: DB):
    sub = await get_subagent_or_404(db, subagent_id)
    try:
        jsonschema.validate(body.arguments, service.input_schema(sub.argument_mode, sub.parameters or []))
    except jsonschema.ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid arguments: {e.message}") from None
    contact_id = None
    if body.conversation_id is not None:
        if not ctx.can("conversations.read"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Needs conversations.read")
        conversation = await db.get(Conversation, body.conversation_id)
        if conversation is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
        contact_id = conversation.contact_id
    actor = Actor.from_ctx(ctx)  # acts as the caller, with the workspace's tool rules for them
    parent = ToolContext(
        tenant_id=ctx.tenant_id,
        conversation_id=body.conversation_id,
        contact_id=contact_id,
        actor=actor,
        blocked=await blocked_by_rules(db, actor),
    )
    spec = service.SubagentSpec.of(sub)
    await db.close()  # nothing more to read: release the connection while the model works

    result = await service.run(parent, spec, body.arguments)
    out = PreviewOut(
        ok=result.status == "completed",
        status=result.status,
        tool_calls=[{k: c.get(k) for k in ("tool", "input", "ok", "error")} for c in result.tool_log],
        run_id=result.run_id,
        model=result.model,
        billed_tokens=result.billed_tokens,
        duration_ms=result.duration_ms,
    )
    error = service.failure(spec, result)
    if error is not None:
        payload = json.loads(error.payload())
        return out.model_copy(update={"error": str(error), "partial_results": payload.get("partial_results", [])})
    return out.model_copy(update=service.parse_answer(result.text))
