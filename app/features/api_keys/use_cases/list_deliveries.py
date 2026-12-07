"""GET /api-keys/{key_id}/webhook/deliveries: the key's most recent webhook deliveries (50), with
their status, attempts and last answer."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.api_keys.dependencies import ApiKeysManagerCtx, get_key_or_404
from app.features.api_keys.models import WebhookDelivery
from app.features.api_keys.schemas import DeliveryOut

router = APIRouter()


@router.get("/{key_id}/webhook/deliveries", response_model=list[DeliveryOut])
async def list_deliveries(key_id: str, ctx: ApiKeysManagerCtx, db: DB):
    await get_key_or_404(db, key_id)
    rows = await db.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.api_key_id == key_id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(50)
    )
    return rows.all()
