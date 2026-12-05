"""workspace-editable agent default permissions

Revision ID: 0010
Revises: 0009
Created: 2026-12-05 23:45:00

A workspace may narrow (or widen) what every agent can do. No row keeps the built-in defaults
(roles.service.DEFAULT_AGENT_PERMISSIONS), so existing workspaces don't change.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "base_role_permissions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "role", name="uq_base_role_permissions_tenant_role"),
    )
    op.create_index(op.f("ix_base_role_permissions_tenant_id"), "base_role_permissions", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("base_role_permissions")
