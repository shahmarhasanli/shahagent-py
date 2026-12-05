"""Web widget module: staff admin slices and public visitor slices, composed into one router.

Public endpoints are rate limited per IP and per session (app.core.ratelimit), since every
visitor message can trigger a paid Claude call. The AI's monthly token budget is the backstop.
"""

from fastapi import APIRouter

from app.features.widget.use_cases import (
    create_widget,
    get_public_config,
    list_visitor_messages,
    list_widgets,
    send_visitor_message,
    start_session,
    stream_visitor,
    update_widget,
)

admin_router = APIRouter(tags=["web widget (admin)"])
for use_case in (list_widgets, create_widget, update_widget):
    admin_router.include_router(use_case.router, prefix="/widgets")

public_router = APIRouter(tags=["web widget (public)"])
for use_case in (get_public_config, start_session, list_visitor_messages, send_visitor_message, stream_visitor):
    public_router.include_router(use_case.router, prefix="/public/widget")

router = APIRouter()
router.include_router(admin_router)
router.include_router(public_router)
