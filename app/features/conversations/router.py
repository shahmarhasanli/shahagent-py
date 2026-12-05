"""Conversations module: composes its use-case slices into one router.

Order matters: `/stream` must be registered before `/{conversation_id}`.
Queries need no tenant_id filter: the request session is bound to the workspace (app.core.tenancy).
"""

from fastapi import APIRouter

from app.features.conversations.use_cases import (
    create_conversation,
    get_conversation,
    ingest_customer_message,
    list_conversations,
    list_messages,
    send_staff_message,
    stream_inbox,
    update_conversation,
)

PREFIX = "/conversations"
router = APIRouter(tags=["conversations"])
for use_case in (
    list_conversations,
    create_conversation,
    stream_inbox,
    get_conversation,
    update_conversation,
    list_messages,
    send_staff_message,
    ingest_customer_message,
):
    router.include_router(use_case.router, prefix=PREFIX)
