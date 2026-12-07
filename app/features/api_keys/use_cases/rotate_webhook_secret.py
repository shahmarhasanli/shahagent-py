"""POST /api-keys/{key_id}/webhook/rotate-secret: replace the webhook signing secret. The new one is
returned this once and signs every delivery from now on, retries included."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.core.deps import DB
from app.features.api_keys.dependencies import ApiKeysManagerCtx, encrypted_webhook_secret, get_key_or_404

router = APIRouter()


class WebhookSecretOut(BaseModel):
    webhook_secret: str


@router.post("/{key_id}/webhook/rotate-secret", response_model=WebhookSecretOut)
async def rotate_webhook_secret(key_id: str, ctx: ApiKeysManagerCtx, db: DB):
    key = await get_key_or_404(db, key_id)
    if not key.webhook_url:
        raise HTTPException(status.HTTP_409_CONFLICT, "Set a webhook URL first")
    secret, key.webhook_secret = encrypted_webhook_secret()
    await db.commit()
    return WebhookSecretOut(webhook_secret=secret)
