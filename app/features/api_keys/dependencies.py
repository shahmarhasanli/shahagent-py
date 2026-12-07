"""Shared by the API key slices and the public API (/api/v1): permission guard, loader and the
dependency that authenticates a request with a key."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import outbound, secrets
from app.core.deps import DB, TenantContext, requires
from app.core.ratelimit import enforce
from app.core.tenancy import SKIP_TENANT_FILTER, set_session_tenant
from app.db import utcnow
from app.features.ai.tools import Actor
from app.features.api_keys import service
from app.features.api_keys.models import ApiKey
from app.features.workflows.models import Workflow
from app.features.workspaces.models import Tenant

ApiKeysManagerCtx = requires("api_keys.manage")

_bearer = HTTPBearer(auto_error=False, description="A workspace API key: sa_...")
_TOUCH_EVERY = timedelta(minutes=1)


async def get_key_or_404(db: AsyncSession, key_id: str) -> ApiKey:
    key = await db.get(ApiKey, key_id)
    if key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    return key


async def checked_scope(
    db: AsyncSession, ctx: TenantContext, permissions: list[str], workflow_ids: list[str]
) -> tuple[list[str], list[str]]:
    """The permissions and workflows a key may get from this member (deduplicated); 422 otherwise.
    A key holds only permissions its creator holds, and only workflows of this workspace."""
    permissions = sorted(set(permissions))
    problems = service.permission_problems(permissions, ctx.permissions)
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "; ".join(problems))
    workflow_ids = list(dict.fromkeys(workflow_ids))
    if workflow_ids:
        found = set((await db.scalars(select(Workflow.id).where(Workflow.id.in_(workflow_ids)))).all())
        unknown = [w for w in workflow_ids if w not in found]
        if unknown:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown workflows: {', '.join(unknown)}")
    return permissions, workflow_ids


async def checked_webhook_url(url: str) -> str:
    """A webhook URL this server may call (https, public address); 422 otherwise."""
    url = url.strip()
    try:
        await outbound.check_url(url)
    except (outbound.BlockedDestination, outbound.OutboundError) as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Webhook URL: {e}") from None
    return url


def encrypted_webhook_secret() -> tuple[str, str]:
    """A new signing secret: (the secret, shown once; what is stored). 422 without
    SECRETS_ENCRYPTION_KEY, since the secret must be readable to sign with."""
    if not secrets.available():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Webhooks need SECRETS_ENCRYPTION_KEY to store their signing secret"
        )
    secret = service.new_webhook_secret()
    return secret, secrets.encrypt(secret)


@dataclass
class ApiKeyContext:
    """A request authenticated with an API key. The session is bound to the key's workspace."""

    key: ApiKey

    @property
    def tenant_id(self) -> str:
        return self.key.tenant_id

    @property
    def actor(self) -> Actor:
        return service.actor_for_key(self.key)


def _unauthorized() -> HTTPException:
    # One answer for a missing, unknown, revoked or expired key, so callers can't probe keys.
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key", headers={"WWW-Authenticate": "Bearer"}
    )


async def get_api_key_context(
    db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> ApiKeyContext:
    if creds is None or not creds.credentials.startswith(service.KEY_PREFIX):
        raise _unauthorized()
    # The one cross-workspace lookup for API keys: the caller only has the key, and the key decides
    # which workspace the request belongs to. Everything after it runs bound to that workspace.
    key = await db.scalar(
        select(ApiKey)
        .where(ApiKey.key_hash == service.hash_key(creds.credentials))
        .execution_options(**{SKIP_TENANT_FILTER: True})
    )
    if not service.usable(key):
        raise _unauthorized()
    tenant = await db.get(Tenant, key.tenant_id)
    if tenant is None or tenant.is_suspended:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Workspace is suspended")
    set_session_tenant(db, key.tenant_id)
    limit = key.rate_limit_per_minute or get_settings().api_key_rate_limit_per_minute
    enforce(f"api_key:{key.id}", limit, 60)
    now = utcnow()
    last = service.aware(key.last_used_at)
    if last is None or now - last >= _TOUCH_EVERY:
        key.last_used_at = now
        await db.commit()
        await db.refresh(key)
    return ApiKeyContext(key=key)


ApiKeyCtx = Annotated[ApiKeyContext, Depends(get_api_key_context)]
