"""timing and steps of AI runs

Revision ID: 0017
Revises: 0016
Created: 2026-12-07 12:00:00

How long a run took, how many model calls it made, its last finish reason and a timed list of
its steps (model calls, tools, the approval wait). Older runs have none.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("duration_ms", sa.Integer(), server_default="0", nullable=False))
    op.add_column("ai_runs", sa.Column("model_calls", sa.Integer(), server_default="0", nullable=False))
    op.add_column("ai_runs", sa.Column("finish", sa.String(length=20), nullable=True))
    # No server default on JSON (Alembic can't compare one): fill old rows, then require it.
    op.add_column("ai_runs", sa.Column("steps", sa.JSON(), nullable=True))
    op.execute("UPDATE ai_runs SET steps = '[]'::json")
    op.alter_column("ai_runs", "steps", nullable=False)


def downgrade() -> None:
    for column in ("steps", "finish", "model_calls", "duration_ms"):
        op.drop_column("ai_runs", column)
