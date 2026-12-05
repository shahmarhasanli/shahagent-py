"""per-workspace access rules for AI tools in staff runs

Revision ID: 0012
Revises: 0011
Created: 2026-12-06 00:15:00

A restricted tool is offered to a team member's AI draft only if they hold ai.manage or are granted
access (access_grants, resource type ai_tool). No row: open to every member with its permissions.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_tool_rules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tool_name", sa.String(length=64), nullable=False),
        sa.Column("restricted", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "tool_name", name="uq_ai_tool_rules_tenant_tool"),
    )
    op.create_index(op.f("ix_ai_tool_rules_tenant_id"), "ai_tool_rules", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("ai_tool_rules")
