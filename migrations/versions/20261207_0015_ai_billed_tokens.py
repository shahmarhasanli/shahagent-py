"""cache writes and billed tokens on AI runs

Revision ID: 0015
Revises: 0014
Created: 2026-12-07 10:00:00

Cache-write tokens were dropped before. `billed_tokens` is what the monthly token limit counts
(output plus input weighted the way the provider bills cache reads and writes). Old runs get
input + output, which is what the limit counted for them (contextual-retrieval runs already
stored weighted input).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("cache_write_tokens", sa.Integer(), server_default="0", nullable=False))
    op.add_column("ai_runs", sa.Column("billed_tokens", sa.Integer(), server_default="0", nullable=False))
    op.execute("UPDATE ai_runs SET billed_tokens = input_tokens + output_tokens")


def downgrade() -> None:
    op.drop_column("ai_runs", "billed_tokens")
    op.drop_column("ai_runs", "cache_write_tokens")
