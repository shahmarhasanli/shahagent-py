"""POST /api-keys/{key_id}/webhook/test: send a signed `ping` to the key's webhook URL now and say
what it answered. Nothing is queued or retried."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.core import secrets
from app.core.deps import DB
from app.db import new_id, utcnow
from app.features.api_keys import webhooks
from app.features.api_keys.dependencies import ApiKeysManagerCtx, get_key_or_404

router = APIRouter()


class WebhookTestOut(BaseModel):
    ok: bool
    status_code: int | None
    error: str | None


@router.post("/{key_id}/webhook/test", response_model=WebhookTestOut)
async def send_test_webhook(key_id: str, ctx: ApiKeysManagerCtx, db: DB):
    key = await get_key_or_404(db, key_id)
    if not key.webhook_url or not key.webhook_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, "Set a webhook URL first")
    try:
        secret = secrets.decrypt(key.webhook_secret)
    except secrets.SecretsUnavailable as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    url = key.webhook_url
    await db.close()  # hold no connection during the call
    delivery_id = new_id()
    payload = {"id": delivery_id, "event": "ping", "created_at": utcnow().isoformat(), "data": {"api_key_id": key_id}}
    attempt = await webhooks.send(url, secret, "ping", delivery_id, payload)
    return WebhookTestOut(ok=attempt.ok, status_code=attempt.status_code, error=attempt.error)
