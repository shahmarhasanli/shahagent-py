from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.features.api_keys import service
from app.features.api_keys.models import ApiKey


class ApiKeyOut(BaseModel):
    """A key as staff see it. The key itself is never returned after it is created."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    prefix: str
    status: str  # active | revoked | expired
    permissions: list[str]
    all_workflows: bool
    workflow_ids: list[str]
    rate_limit_per_minute: int | None
    webhook_url: str | None
    has_webhook_secret: bool
    created_by: str | None
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    webhook_secret: str | None = None  # only in the answer that creates or rotates it


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    event: str
    status: str  # pending | delivered | failed
    attempts: int
    next_attempt_at: datetime
    last_status_code: int | None
    last_error: str | None
    created_at: datetime
    delivered_at: datetime | None
    payload: dict


def key_out(key: ApiKey) -> ApiKeyOut:
    return ApiKeyOut(
        id=key.id,
        name=key.name,
        prefix=key.prefix,
        status=service.status_of(key),
        permissions=key.permissions or [],
        all_workflows=key.all_workflows,
        workflow_ids=key.workflow_ids or [],
        rate_limit_per_minute=key.rate_limit_per_minute,
        webhook_url=key.webhook_url,
        has_webhook_secret=key.webhook_secret is not None,
        created_by=key.created_by,
        created_at=key.created_at,
        last_used_at=key.last_used_at,
        expires_at=key.expires_at,
        revoked_at=key.revoked_at,
    )
