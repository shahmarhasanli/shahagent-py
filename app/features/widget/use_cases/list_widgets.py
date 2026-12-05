"""GET /widgets: the workspace's web chat widgets (staff)."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.widget.models import WebWidget
from app.features.widget.schemas import WidgetOut

router = APIRouter()


@router.get("", response_model=list[WidgetOut])
async def list_widgets(ctx: Ctx, db: DB):
    return (await db.scalars(select(WebWidget))).all()
