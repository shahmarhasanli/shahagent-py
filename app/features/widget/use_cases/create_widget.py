"""POST /widgets: create a web chat widget and its public key (admins)."""

from fastapi import APIRouter, status

from app.core.deps import DB
from app.features.widget.dependencies import WidgetManagerCtx
from app.features.widget.models import WebWidget
from app.features.widget.schemas import WidgetIn, WidgetOut

router = APIRouter()


@router.post("", response_model=WidgetOut, status_code=status.HTTP_201_CREATED)
async def create_widget(body: WidgetIn, ctx: WidgetManagerCtx, db: DB):
    widget = WebWidget(**body.model_dump(exclude_none=True))
    db.add(widget)
    await db.commit()
    await db.refresh(widget)
    return widget
