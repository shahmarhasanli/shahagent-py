"""restricted internal documents and access grants

Revision ID: 0009
Revises: 0008
Created: 2026-12-05 23:30:00

`access_grants` opens a restricted item to a custom role or a member (app/features/roles); the
first kind of item is a knowledge document, flagged by `knowledge_documents.access_restricted`.
Existing documents stay unrestricted.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "access_grants",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("resource_type", sa.String(length=50), nullable=False),
        sa.Column("resource_id", sa.String(length=36), nullable=False),
        sa.Column("subject_type", sa.String(length=10), nullable=False),
        sa.Column("subject_id", sa.String(length=36), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "resource_type", "resource_id", "subject_type", "subject_id", name="uq_access_grants_resource_subject"
        ),
    )
    op.create_index("ix_access_grants_resource", "access_grants", ["resource_type", "resource_id"])
    op.create_index(op.f("ix_access_grants_tenant_id"), "access_grants", ["tenant_id"])
    op.add_column(
        "knowledge_documents",
        sa.Column("access_restricted", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("knowledge_documents", "access_restricted")
    op.drop_table("access_grants")
