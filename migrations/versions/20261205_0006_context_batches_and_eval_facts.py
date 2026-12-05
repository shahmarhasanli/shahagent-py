"""context batches, eval facts and negatives, per-workspace rerank threshold

Revision ID: 0006
Revises: 0005
Created: 2026-12-05 21:00:00

- knowledge_documents.context_batch: the Message Batch writing chunk contexts, while it runs.
- knowledge_eval_cases.expected_facts: facts a correct answer contains (answer-level checks).
- knowledge_eval_cases.expected_document_id becomes nullable: a question the knowledge base should
  not answer. Downgrading deletes those questions.
- knowledge_settings.rerank_min_score: the workspace's tuned reranker cut-off.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("knowledge_documents", sa.Column("context_batch", sa.JSON(), nullable=True))
    # The default only fills existing rows; JSON has no equality, so it isn't kept as a default.
    op.add_column("knowledge_eval_cases", sa.Column("expected_facts", sa.JSON(), server_default="[]", nullable=False))
    op.alter_column("knowledge_eval_cases", "expected_facts", server_default=None)
    op.alter_column("knowledge_eval_cases", "expected_document_id", existing_type=sa.String(length=36), nullable=True)
    op.add_column("knowledge_settings", sa.Column("rerank_min_score", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("knowledge_settings", "rerank_min_score")
    op.execute("DELETE FROM knowledge_eval_cases WHERE expected_document_id IS NULL")
    op.alter_column("knowledge_eval_cases", "expected_document_id", existing_type=sa.String(length=36), nullable=False)
    op.drop_column("knowledge_eval_cases", "expected_facts")
    op.drop_column("knowledge_documents", "context_batch")
