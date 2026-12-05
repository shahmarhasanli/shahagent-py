"""saved state of paused agent runs (LangGraph checkpoints)

Revision ID: 0014
Revises: 0013
Created: 2026-12-06 10:00:00

A run that waits for staff (a refund above the AI limit) is saved here and resumed when staff
decide (app/features/ai/checkpoints.py). Both tables are tenant-owned.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_graph_checkpoints",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=255), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=64), nullable=False),
        sa.Column("parent_checkpoint_id", sa.String(length=64), nullable=True),
        sa.Column("checkpoint_type", sa.String(length=20), nullable=False),
        sa.Column("checkpoint", sa.LargeBinary(), nullable=False),
        sa.Column("metadata_type", sa.String(length=20), nullable=False),
        sa.Column("checkpoint_metadata", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("thread_id", "checkpoint_ns", "checkpoint_id", name="uq_ai_graph_checkpoints_id"),
    )
    op.create_index(op.f("ix_ai_graph_checkpoints_thread_id"), "ai_graph_checkpoints", ["thread_id"])
    op.create_index(op.f("ix_ai_graph_checkpoints_tenant_id"), "ai_graph_checkpoints", ["tenant_id"])
    op.create_table(
        "ai_graph_writes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=255), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("task_path", sa.String(length=255), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=100), nullable=False),
        sa.Column("value_type", sa.String(length=20), nullable=False),
        sa.Column("value", sa.LargeBinary(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx", name="uq_ai_graph_writes_task_idx"
        ),
    )
    op.create_index(op.f("ix_ai_graph_writes_thread_id"), "ai_graph_writes", ["thread_id"])
    op.create_index(op.f("ix_ai_graph_writes_tenant_id"), "ai_graph_writes", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("ai_graph_writes")
    op.drop_table("ai_graph_checkpoints")
