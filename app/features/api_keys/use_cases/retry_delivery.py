"""POST /api-keys/deliveries/{delivery_id}/retry: send a failed (or waiting) delivery again now,
with a fresh set of attempts. 409 once it was delivered."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.db import utcnow
from app.features.api_keys import service
from app.features.api_keys.dependencies import ApiKeysManagerCtx
from app.features.api_keys.models import DeliveryStatus, WebhookDelivery
from app.features.api_keys.schemas import DeliveryOut

router = APIRouter()


@router.post("/deliveries/{delivery_id}/retry", response_model=DeliveryOut)
async def retry_delivery(delivery_id: str, ctx: ApiKeysManagerCtx, db: DB):
    delivery = await db.get(WebhookDelivery, delivery_id)
    if delivery is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Delivery not found")
    if delivery.status == DeliveryStatus.DELIVERED:
        raise HTTPException(status.HTTP_409_CONFLICT, "This delivery was already delivered")
    delivery.status, delivery.attempts, delivery.next_attempt_at = DeliveryStatus.PENDING, 0, utcnow()
    await db.commit()
    await db.refresh(delivery)
    for notify in list(service.delivery_listeners):
        notify()
    return delivery
