"""AI runs record the workflow run they belong to

Revision ID: 0024
Revises: 0023
Created: 2026-12-11 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("workflow_run_id", sa.String(length=36), nullable=True))
    op.create_index(op.f("ix_ai_runs_workflow_run_id"), "ai_runs", ["workflow_run_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_ai_runs_workflow_run_id"), table_name="ai_runs")
    op.drop_column("ai_runs", "workflow_run_id")
