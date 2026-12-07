"""AI runs record the run that started them (subagent runs)

Revision ID: 0022
Revises: 0021
Created: 2026-12-10 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("parent_run_id", sa.String(length=36), nullable=True))
    op.create_index(op.f("ix_ai_runs_parent_run_id"), "ai_runs", ["parent_run_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_ai_runs_parent_run_id"), table_name="ai_runs")
    op.drop_column("ai_runs", "parent_run_id")
