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

from app.features.workspaces.models import Role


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
