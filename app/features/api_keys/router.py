"""Workspace API keys under /api-keys (all need api_keys.manage). The public API the keys
authenticate on (/v1) lives with the module it serves (app/features/workflows)."""

from fastapi import APIRouter

from app.features.api_keys.use_cases import (
    create_key,
    delete_key,
    get_key,
    list_deliveries,
    list_keys,
    retry_delivery,
    revoke_key,
    rotate_webhook_secret,
    send_test_webhook,
    update_key,
)

router = APIRouter(tags=["api-keys"])
for use_case in (
    list_keys,
    create_key,
    retry_delivery,  # static path before /{key_id}
    get_key,
    update_key,
    revoke_key,
    delete_key,
    rotate_webhook_secret,
    send_test_webhook,
    list_deliveries,
):
    router.include_router(use_case.router, prefix="/api-keys")
