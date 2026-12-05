"""PATCH /widgets/{id}: change a widget's branding, origins or visitor rules (admins)."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.features.widget.dependencies import WidgetManagerCtx
from app.features.widget.models import WebWidget
from app.features.widget.schemas import WidgetIn, WidgetOut

router = APIRouter()


@router.patch("/{widget_id}", response_model=WidgetOut)
async def update_widget(widget_id: str, body: WidgetIn, ctx: WidgetManagerCtx, db: DB):
    widget = await db.get(WebWidget, widget_id)
    if widget is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Widget not found")
    for key, value in body.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(widget, key, value)
    await db.commit()
    await db.refresh(widget)
    return widget
