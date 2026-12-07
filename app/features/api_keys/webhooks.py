"""Sending webhooks to the URL an API key has set.

- Each delivery is signed: `X-ShahAgent-Signature: t=<unix time>,v1=<hex HMAC-SHA256>` over
  `"<t>.<body>"` with the key's webhook secret, plus `X-ShahAgent-Event` and `X-ShahAgent-Delivery`.
  Receivers check the HMAC and reject old timestamps.
- A 2xx answer delivers it. Anything else (an error status, a timeout, a refused address) is tried
  again later: attempts go out at once, then after 30 s, 2 min, 10 min and 1 h. After the last one
  the delivery is `failed`; staff can retry it.
- Every call goes through the outbound guard (app/core/outbound.py): https only, no private
  addresses (OUTBOUND_ALLOW_PRIVATE lifts that in development).
- Deliveries are claimed with FOR UPDATE SKIP LOCKED and leased, so several API processes share
  them and a crash only delays one.
"""

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import timedelta

import httpx
from sqlalchemy import delete, select

from app.config import get_settings
from app.core import outbound, secrets
from app.core.tenancy import SKIP_TENANT_FILTER, tenant_session
from app.db import SessionLocal, utcnow
from app.features.api_keys.models import ApiKey, DeliveryStatus, WebhookDelivery

RETRY_AFTER = (30, 120, 600, 3600)  # seconds before attempts 2, 3, 4 and 5
MAX_ATTEMPTS = len(RETRY_AFTER) + 1
_LEASE = timedelta(minutes=2)  # a claimed delivery isn't claimed again for this long
_ERROR_CHARS = 500


def signature(secret: str, body: bytes, timestamp: int) -> str:
    digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def body_of(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str).encode()


@dataclass
class Attempt:
    ok: bool
    status_code: int | None = None
    error: str | None = None


async def send(url: str, secret: str, event: str, delivery_id: str, payload: dict) -> Attempt:
    """POST one signed payload. Never raises."""
    body = body_of(payload)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "ShahAgent-Webhooks/1",
        "X-ShahAgent-Event": event,
        "X-ShahAgent-Delivery": delivery_id,
        "X-ShahAgent-Signature": signature(secret, body, int(time.time())),
    }
    try:
        async with outbound.guarded_client(timeout=get_settings().webhook_timeout_seconds) as client:
            r = await client.post(url, content=body, headers=headers)
    except outbound.BlockedDestination as e:
        return Attempt(ok=False, error=str(e))
    except httpx.TimeoutException:
        return Attempt(ok=False, error="Timed out")
    except (httpx.HTTPError, outbound.OutboundError) as e:
        return Attempt(ok=False, error=f"Couldn't connect: {type(e).__name__}")
    if 200 <= r.status_code < 300:
        return Attempt(ok=True, status_code=r.status_code)
    return Attempt(ok=False, status_code=r.status_code, error=f"Answered {r.status_code}")


async def claim_next() -> tuple[str, str] | None:
    """Lease the oldest due delivery of any workspace: (delivery id, workspace id), or None."""
    now = utcnow()
    async with SessionLocal() as db:
        delivery = await db.scalar(
            select(WebhookDelivery)
            .where(WebhookDelivery.status == DeliveryStatus.PENDING, WebhookDelivery.next_attempt_at <= now)
            .order_by(WebhookDelivery.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            # The worker serves every workspace, so it looks across them for due deliveries. It only
            # leases the row here; the delivery is then sent and recorded bound to its workspace.
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
        if delivery is None:
            return None
        delivery.next_attempt_at = now + _LEASE
        claimed = (delivery.id, delivery.tenant_id)
        await db.commit()
        return claimed


async def deliver(delivery_id: str, tenant_id: str) -> None:
    """Send one claimed delivery and record the outcome. Never raises."""
    async with tenant_session(tenant_id) as db:
        delivery = await db.get(WebhookDelivery, delivery_id)
        if delivery is None or delivery.status != DeliveryStatus.PENDING:
            return
        key = await db.get(ApiKey, delivery.api_key_id)
        url, event, payload = (key.webhook_url if key else None), delivery.event, delivery.payload
        try:
            secret = secrets.decrypt(key.webhook_secret) if key and key.webhook_secret else None
        except secrets.SecretsUnavailable:
            secret = None
    if not url or not secret:
        attempt = Attempt(ok=False, error="The API key's webhook was removed or can't be signed")
        await _record(tenant_id, delivery_id, attempt, final=True)
        return
    await _record(tenant_id, delivery_id, await send(url, secret, event, delivery_id, payload))


async def _record(tenant_id: str, delivery_id: str, attempt: Attempt, *, final: bool = False) -> None:
    async with tenant_session(tenant_id) as db:
        delivery = await db.get(WebhookDelivery, delivery_id)
        if delivery is None:
            return
        delivery.attempts += 1
        delivery.last_status_code = attempt.status_code
        delivery.last_error = attempt.error[:_ERROR_CHARS] if attempt.error else None
        if attempt.ok:
            delivery.status, delivery.delivered_at = DeliveryStatus.DELIVERED, utcnow()
        elif final or delivery.attempts >= MAX_ATTEMPTS:
            delivery.status = DeliveryStatus.FAILED
        else:
            delivery.next_attempt_at = utcnow() + timedelta(seconds=RETRY_AFTER[delivery.attempts - 1])
        await db.commit()


async def delete_old() -> int:
    cutoff = utcnow() - timedelta(days=get_settings().webhook_delivery_days)
    async with SessionLocal() as db:
        result = await db.execute(
            delete(WebhookDelivery)
            .where(WebhookDelivery.created_at < cutoff)
            # Retention across every workspace; it only removes old delivery rows.
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
        await db.commit()
        return result.rowcount or 0
