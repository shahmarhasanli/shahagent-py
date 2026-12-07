"""POST /v1/workflows/{slug}/runs: start a workflow with an API key. With `wait` (up to 30 s) the
answer comes once the run finishes (200); otherwise, or if it takes longer, 202 with the run as it
is, to poll at GET /v1/runs/{id}. An `Idempotency-Key` header makes a retry return the same run."""

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.api_keys import service as api_keys
from app.features.api_keys.dependencies import ApiKeyCtx
from app.features.workflows.dependencies import queue_run, wait_for_run
from app.features.workflows.models import RunStatus, Workflow
from app.features.workflows.schemas import PublicRunOut, public_run

router = APIRouter()


class PublicRunIn(BaseModel):
    input: dict = Field(default_factory=dict)
    wait: float = Field(default=0, ge=0, le=30, description="Seconds to wait for the result")


@router.post(
    "/workflows/{slug}/runs",
    response_model=PublicRunOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={200: {"model": PublicRunOut, "description": "The run finished within `wait`"}},
)
async def public_start_run(
    slug: str,
    body: PublicRunIn,
    ctx: ApiKeyCtx,
    db: DB,
    response: Response,
    idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
):
    wf = await db.scalar(select(Workflow).where(Workflow.slug == slug))
    if wf is None or not api_keys.can_start(ctx.key, wf.id):  # the same answer: keys can't probe slugs
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workflow not found")
    run, _ = await queue_run(db, wf, body.input, key=ctx.key, idempotency_key=idempotency_key or None)
    tenant_id, run_id = ctx.tenant_id, run.id
    if body.wait > 0 and run.status not in RunStatus.FINISHED:
        await db.close()  # hold no connection while waiting
        run = await wait_for_run(tenant_id, run_id, body.wait) or run
    if run.status in RunStatus.FINISHED:
        response.status_code = status.HTTP_200_OK
    return public_run(run)
