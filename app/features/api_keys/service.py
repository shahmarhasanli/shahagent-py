"""API keys: making them, recognising them, and who a run started with one acts as.

A key is `sa_` + 40 random base62 characters. It is high-entropy, so a plain SHA-256 is enough to
store it (no slow password hash) and lets a request find its key with one indexed lookup.
"""

import hashlib
import secrets
import string
from datetime import UTC, datetime

from app.db import new_id, utcnow
from app.features.ai.tools import Actor
from app.features.api_keys.models import ApiKey, WebhookDelivery

KEY_PREFIX = "sa_"
_KEY_CHARS = 40
_DISPLAY_CHARS = 10  # stored and shown, e.g. "sa_Xy12abc"
_ALPHABET = string.ascii_letters + string.digits

# What a key may hold: the permissions tools check (app/features/ai/tools.py). Workspace MCP and API
# tools and subagents need none. Keys only start workflows, so nothing else would mean anything.
KEY_PERMISSIONS = ("knowledge.read", "contacts.read", "conversations.read")


class KeyStatus:
    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"


def generate() -> tuple[str, str, str]:
    """A new key: (the key, its display prefix, its hash). Only the last two are stored."""
    key = KEY_PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(_KEY_CHARS))
    return key, key[:_DISPLAY_CHARS], hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def aware(moment: datetime | None) -> datetime | None:
    return moment.replace(tzinfo=UTC) if moment is not None and moment.tzinfo is None else moment


def status_of(key: ApiKey, now: datetime | None = None) -> str:
    if key.revoked_at is not None:
        return KeyStatus.REVOKED
    expires = aware(key.expires_at)
    if expires is not None and expires <= (now or utcnow()):
        return KeyStatus.EXPIRED
    return KeyStatus.ACTIVE


def usable(key: ApiKey | None) -> bool:
    return key is not None and status_of(key) == KeyStatus.ACTIVE


def can_start(key: ApiKey, workflow_id: str) -> bool:
    """Whether the workflow is in the key's scope."""
    return key.all_workflows or workflow_id in (key.workflow_ids or [])


def actor_for_key(key: ApiKey) -> Actor:
    """Who a run started with this key acts as: the key's own permissions, no user and no custom
    roles. Restricted documents and tools stay out of reach (they need a user or a grant)."""
    allowed = frozenset(p for p in key.permissions or [] if p in KEY_PERMISSIONS)
    return Actor(user_id=None, permissions=allowed, api_key_id=key.id)


def permission_problems(requested: list[str], held: frozenset[str]) -> list[str]:
    """Why these permissions can't go on a key made by someone holding `held`."""
    problems = [f"{p} can't be given to an API key" for p in requested if p not in KEY_PERMISSIONS]
    problems += [f"you don't hold {p}" for p in requested if p in KEY_PERMISSIONS and p not in held]
    return problems


# ---------- webhooks ----------

WEBHOOK_SECRET_PREFIX = "whsec_"


def new_webhook_secret() -> str:
    return WEBHOOK_SECRET_PREFIX + secrets.token_urlsafe(32)


delivery_listeners: list = []  # the webhook worker's wake-up (worker.py)


async def queue_event(db, api_key_id: str | None, event: str, data: dict) -> bool:
    """Add a webhook delivery for the key's URL to `db` (the caller commits it with the change it
    reports, so neither happens without the other). False when the key has no webhook."""
    key = await db.get(ApiKey, api_key_id) if api_key_id else None
    if key is None or not key.webhook_url:
        return False
    delivery = WebhookDelivery(id=new_id(), api_key_id=key.id, event=event)
    delivery.payload = {"id": delivery.id, "event": event, "created_at": utcnow().isoformat(), "data": data}
    db.add(delivery)
    for notify in list(delivery_listeners):
        notify()
    return True
