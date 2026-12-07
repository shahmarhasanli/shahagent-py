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

from dataclasses import dataclass, field

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.roles.models import AccessGrant, BaseRolePermissions, MemberRole, SubjectType, WorkspaceRole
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
        Permission("conversations.read"),  # inbox: conversations, messages, live updates, AI runs
        Permission("conversations.reply"),  # reply, notes, status, AI mute, new conversations, reply now
        Permission("contacts.read"),
        Permission("contacts.manage"),  # create, edit, delete contacts
        Permission("knowledge.read"),  # documents, search, search log, quality checks
        Permission("knowledge.manage"),  # add, edit, delete and restrict knowledge documents
        Permission("ai.draft"),  # draft replies with AI, acting as the member
        Permission("ai.manage"),  # AI settings and which roles may use which AI tools
        Permission("tools.read"),  # see the workspace's MCP servers, API connections and their tools
        Permission("tools.manage"),  # add, edit, publish and delete them (and their credentials)
        Permission("subagents.read"),  # see the workspace's subagents and the tools they may use
        Permission("subagents.manage"),  # create, edit, publish, preview and delete subagents
        Permission("workflows.read"),  # see workflows and their runs
        Permission("workflows.manage"),  # create, edit, run, cancel and delete workflows
        # create, scope and revoke workspace API keys (owners and admins: a key acts on its own)
        Permission("api_keys.manage", assignable=False),
        Permission("refunds.approve"),  # approve or decline refunds above the AI's limit
        Permission("widgets.manage"),  # create and edit website chat widgets
        Permission("members.manage", assignable=False),  # add team members
        Permission("roles.manage", assignable=False),  # create roles, assign them, set agent defaults
    )
}

# What agents can do unless the workspace changes it (PUT /roles/base/agent): what they could do
# before permissions existed, plus drafting with AI.
DEFAULT_AGENT_PERMISSIONS = frozenset(
    {
        "conversations.read",
        "conversations.reply",
        "contacts.read",
        "contacts.manage",
        "knowledge.read",
        "ai.draft",
    }
)

BASE_ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.owner: frozenset(PERMISSIONS),
    Role.admin: frozenset(PERMISSIONS),
    Role.agent: DEFAULT_AGENT_PERMISSIONS,
}


def effective_permissions(
    base_role: Role,
    custom_role_permissions: list[list[str]] | None = None,
    agent_base: frozenset[str] | None = None,
) -> frozenset[str]:
    """Base role permissions plus the assignable permissions of the member's custom roles.
    `agent_base`: the workspace's own agent defaults, if it set them."""
    if base_role == Role.agent and agent_base is not None:
        granted = set(agent_base)
    else:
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


async def agent_base_permissions(db: AsyncSession) -> frozenset[str] | None:
    """The session workspace's agent defaults, or None when it uses DEFAULT_AGENT_PERMISSIONS."""
    codes = await db.scalar(select(BaseRolePermissions.permissions).where(BaseRolePermissions.role == Role.agent.value))
    if codes is None:
        return None
    return frozenset(c for c in codes if c in PERMISSIONS and PERMISSIONS[c].assignable)


async def is_member(db: AsyncSession, tenant_id: str, user_id: str) -> bool:
    # Membership isn't tenant-owned, so filter by workspace explicitly.
    return bool(
        await db.scalar(select(Membership.id).where(Membership.tenant_id == tenant_id, Membership.user_id == user_id))
    )


async def delete_role(db: AsyncSession, role: WorkspaceRole) -> None:
    """Delete a role; its assignments go with it (ON DELETE CASCADE) and so do its access grants."""
    await db.execute(
        delete(AccessGrant).where(AccessGrant.subject_type == SubjectType.ROLE, AccessGrant.subject_id == role.id)
    )
    await db.delete(role)
    await db.commit()


# ---------- access to restricted items ----------


@dataclass(frozen=True)
class Reader:
    """Who is asking for a restricted item. `can_manage`: holds the module's manage permission,
    which opens every item of that module. A reader with no user (customers, background work)
    only gets unrestricted items: access fails closed."""

    user_id: str | None = None
    role_ids: frozenset[str] = field(default_factory=frozenset)
    can_manage: bool = False

    @classmethod
    def from_ctx(cls, ctx, manage_permission: str) -> "Reader":
        """`ctx` is an app.core.deps.TenantContext; role_ids holds only active custom roles."""
        return cls(user_id=ctx.user.id, role_ids=ctx.role_ids, can_manage=ctx.can(manage_permission))


NOBODY = Reader()  # customers and background work: unrestricted items only


def _granted_to(reader: Reader) -> ColumnElement[bool]:
    """SQL on AccessGrant: the grant names the reader or one of their (active) custom roles."""
    subject = and_(AccessGrant.subject_type == SubjectType.USER, AccessGrant.subject_id == reader.user_id)
    if reader.role_ids:
        subject = or_(
            subject,
            and_(AccessGrant.subject_type == SubjectType.ROLE, AccessGrant.subject_id.in_(sorted(reader.role_ids))),
        )
    return subject


def grant_exists(resource_type: str, resource_id: ColumnElement, reader: Reader) -> ColumnElement[bool]:
    """SQL: a grant opens the item `resource_id` to the reader (by user or by one of their roles).
    Tenant filtering applies to the subquery like to any ORM select."""
    return exists().where(
        AccessGrant.resource_type == resource_type, AccessGrant.resource_id == resource_id, _granted_to(reader)
    )


async def granted_ids(db: AsyncSession, resource_type: str, resource_ids: list[str], reader: Reader) -> set[str]:
    """Which of `resource_ids` a grant opens to the reader."""
    if not resource_ids or reader.user_id is None:
        return set()
    rows = await db.scalars(
        select(AccessGrant.resource_id).where(
            AccessGrant.resource_type == resource_type,
            AccessGrant.resource_id.in_(resource_ids),
            _granted_to(reader),
        )
    )
    return set(rows.all())


async def grants_for(db: AsyncSession, resource_type: str, resource_id: str) -> tuple[list[str], list[str]]:
    """(role ids, user ids) granted access to one item."""
    rows = await db.execute(
        select(AccessGrant.subject_type, AccessGrant.subject_id).where(
            AccessGrant.resource_type == resource_type, AccessGrant.resource_id == resource_id
        )
    )
    role_ids, user_ids = [], []
    for subject_type, subject_id in rows.all():
        (role_ids if subject_type == SubjectType.ROLE else user_ids).append(subject_id)
    return sorted(role_ids), sorted(user_ids)


async def set_grants(
    db: AsyncSession,
    tenant_id: str,
    resource_type: str,
    resource_id: str,
    *,
    role_ids: list[str],
    user_ids: list[str],
    created_by: str | None,
) -> None:
    """Replace an item's grants. Every role must be this workspace's and every user a member of it
    (422 otherwise). Doesn't commit."""
    role_ids, user_ids = sorted(set(role_ids)), sorted(set(user_ids))
    if role_ids:
        found = set((await db.scalars(select(WorkspaceRole.id).where(WorkspaceRole.id.in_(role_ids)))).all())
        if found != set(role_ids):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown role")
    if user_ids:
        # Membership isn't tenant-owned, so filter by workspace explicitly.
        found = set(
            (
                await db.scalars(
                    select(Membership.user_id).where(
                        Membership.tenant_id == tenant_id, Membership.user_id.in_(user_ids)
                    )
                )
            ).all()
        )
        if found != set(user_ids):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Not a member of this workspace")
    await delete_grants(db, resource_type, resource_id)
    for subject_type, ids in ((SubjectType.ROLE, role_ids), (SubjectType.USER, user_ids)):
        for subject_id in ids:
            db.add(
                AccessGrant(
                    resource_type=resource_type,
                    resource_id=resource_id,
                    subject_type=subject_type,
                    subject_id=subject_id,
                    created_by=created_by,
                )
            )


async def delete_grants(db: AsyncSession, resource_type: str, resource_id: str) -> None:
    await db.execute(
        delete(AccessGrant).where(AccessGrant.resource_type == resource_type, AccessGrant.resource_id == resource_id)
    )
