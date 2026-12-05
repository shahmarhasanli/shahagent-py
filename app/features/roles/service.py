"""Permissions and roles (port of ShahAgent-BE `Features/Roles`, see its docs/roles-and-permissions.md).

Three ideas, kept apart:

- Permissions: what someone may do. Codes from PERMISSIONS below; endpoints check them with
  `app.core.deps.require_permission`.
- Roles: who someone is. Every member has a base role (owner, admin or agent). Owners and admins
  hold every permission, like the BE's system Administrator role. Agents get
  BASE_ROLE_PERMISSIONS[agent]. Workspaces can add custom roles that carry extra permissions.
- Access grants: which specific items (a restricted knowledge document, later an AI tool) a role
  or a member may use.

A member's permissions are their base role's plus those of their custom roles.
"""

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.roles.models import MemberRole, WorkspaceRole
from app.features.workspaces.models import Membership, Role


@dataclass(frozen=True)
class Permission:
    code: str
    # Whether a custom role may carry it. Permissions that let someone change who has which
    # permission stay with owners and admins, so nobody can give themselves more.
    assignable: bool = True


PERMISSIONS: dict[str, Permission] = {
    p.code: p
    for p in (
        Permission("knowledge.manage"),  # add, edit, delete and restrict knowledge documents
        Permission("roles.manage", assignable=False),  # create roles and assign them
    )
}

BASE_ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.owner: frozenset(PERMISSIONS),
    Role.admin: frozenset(PERMISSIONS),
    Role.agent: frozenset(),
}


def effective_permissions(base_role: Role, custom_role_permissions: list[list[str]] | None = None) -> frozenset[str]:
    """Base role permissions plus the assignable permissions of the member's custom roles."""
    granted = set(BASE_ROLE_PERMISSIONS.get(base_role, frozenset()))
    for codes in custom_role_permissions or []:
        granted.update(c for c in codes if c in PERMISSIONS and PERMISSIONS[c].assignable)
    return frozenset(granted)


def check_assignable(codes: list[str]) -> list[str]:
    """The codes, de-duplicated, or 422 if one is unknown or reserved for owners and admins."""
    bad = [c for c in codes if c not in PERMISSIONS or not PERMISSIONS[c].assignable]
    if bad:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Permissions a role can't carry: {', '.join(bad)}")
    return sorted(set(codes))


async def member_custom_roles(db: AsyncSession, user_id: str) -> list[tuple[str, list[str]]]:
    """(role id, permissions) of the member's active custom roles in the session's workspace."""
    rows = await db.execute(
        select(WorkspaceRole.id, WorkspaceRole.permissions)
        .join(MemberRole, MemberRole.role_id == WorkspaceRole.id)
        .where(MemberRole.user_id == user_id, WorkspaceRole.is_active.is_(True))
    )
    return [(role_id, list(perms or [])) for role_id, perms in rows.all()]


async def is_member(db: AsyncSession, tenant_id: str, user_id: str) -> bool:
    # Membership isn't tenant-owned, so filter by workspace explicitly.
    return bool(
        await db.scalar(select(Membership.id).where(Membership.tenant_id == tenant_id, Membership.user_id == user_id))
    )


async def delete_role(db: AsyncSession, role: WorkspaceRole) -> None:
    """Delete a role; its assignments go with it (ON DELETE CASCADE)."""
    await db.delete(role)
    await db.commit()
