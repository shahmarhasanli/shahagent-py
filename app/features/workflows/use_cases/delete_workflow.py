"""DELETE /workflows/{id}: remove a workflow. Its past runs stay in the history; queued runs still
run with the definition they started with."""

from fastapi import APIRouter, Response, status

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsManagerCtx, get_workflow_or_404

router = APIRouter()


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(workflow_id: str, ctx: WorkflowsManagerCtx, db: DB):
    await db.delete(await get_workflow_or_404(db, workflow_id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
