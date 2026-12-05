"""knowledge retrieval logs

Revision ID: 0004
Revises: 0003
Created: 2026-12-05 19:00:00

One row per knowledge search (staff test search or the AI's tool call): queries, stage timings,
results. Old rows are deleted by the application after KNOWLEDGE_RETRIEVAL_LOG_DAYS.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "knowledge_retrieval_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("queries", sa.JSON(), nullable=False),
        sa.Column("audience", sa.String(length=20), nullable=False),
        sa.Column("reranked", sa.Boolean(), nullable=False),
        sa.Column("stages", sa.JSON(), nullable=False),
        sa.Column("results", sa.JSON(), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("total_ms", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_knowledge_retrieval_logs_conversation_id"), "knowledge_retrieval_logs", ["conversation_id"]
    )
    op.create_index(op.f("ix_knowledge_retrieval_logs_created_at"), "knowledge_retrieval_logs", ["created_at"])
    op.create_index(op.f("ix_knowledge_retrieval_logs_tenant_id"), "knowledge_retrieval_logs", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("knowledge_retrieval_logs")
