"""DELETE /tools/api-tools/{id}: remove an API tool from every use case, with its access rule."""

from fastapi import APIRouter, Response, status

from app.core.deps import DB
from app.features.api_tools.dependencies import ToolsManagerCtx, forget_tools, get_tool_or_404

router = APIRouter()


@router.delete("/{tool_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tool(tool_id: str, ctx: ToolsManagerCtx, db: DB):
    tool = await get_tool_or_404(db, tool_id)
    await forget_tools(db, [tool.name])
    await db.delete(tool)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
