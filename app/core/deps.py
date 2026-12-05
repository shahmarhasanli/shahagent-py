from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import set_session_tenant
from app.db import get_db
from app.features.workspaces.models import Membership, Role, Tenant, User
from app.security import decode_token

bearer = HTTPBearer(auto_error=False)

# The request's session. FastAPI caches it per request, so once a tenant dependency binds a
# workspace to it, every query in the route is scoped automatically (see app.core.tenancy).
DB = Annotated[AsyncSession, Depends(get_db)]


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


async def get_current_user(db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    if creds is None:
        raise _unauthorized()
    try:
        payload = decode_token(creds.credentials, "access")
    except jwt.PyJWTError:
        raise _unauthorized("Invalid or expired token") from None
    user = await db.get(User, payload["sub"])
    if user is None or not user.is_active:
        raise _unauthorized()
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


@dataclass
class TenantContext:
    tenant: Tenant
    user: User
    role: Role

    @property
    def tenant_id(self) -> str:
        return self.tenant.id


async def get_tenant_context(
    db: DB,
    user: CurrentUser,
    x_tenant_id: Annotated[str, Header(description="Workspace (tenant) id")],
) -> TenantContext:
    membership = await db.scalar(
        select(Membership).where(Membership.user_id == user.id, Membership.tenant_id == x_tenant_id)
    )
    if membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not a member of this workspace")
    tenant = membership.tenant
    if tenant.is_suspended:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Workspace is suspended")
    set_session_tenant(db, tenant.id)
    return TenantContext(tenant=tenant, user=user, role=membership.role)


Ctx = Annotated[TenantContext, Depends(get_tenant_context)]


def require_role(*roles: Role):
    async def checker(ctx: Ctx) -> TenantContext:
        if ctx.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient role")
        return ctx

    return checker


AdminCtx = Annotated[TenantContext, Depends(require_role(Role.owner, Role.admin))]
