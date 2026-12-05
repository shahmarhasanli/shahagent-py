"""GET /public/widget/{key}/config: branding the widget shows before a chat starts (public)."""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.core.deps import DB
from app.features.ai.service import get_ai_settings
from app.features.widget.dependencies import load_widget

router = APIRouter()


class WidgetPublicConfig(BaseModel):
    brand_name: str
    welcome_title: str
    welcome_message: str
    primary_color: str
    require_visitor_email: bool
    assistant_name: str


@router.get("/{widget_key}/config", response_model=WidgetPublicConfig)
async def widget_config(widget_key: str, request: Request, db: DB):
    widget = await load_widget(db, widget_key, request.headers.get("origin"))
    ai = await get_ai_settings(db, widget.tenant_id)
    return WidgetPublicConfig(
        brand_name=widget.brand_name,
        welcome_title=widget.welcome_title,
        welcome_message=widget.welcome_message,
        primary_color=widget.primary_color,
        require_visitor_email=widget.require_visitor_email,
        assistant_name=ai.assistant_name,
    )
