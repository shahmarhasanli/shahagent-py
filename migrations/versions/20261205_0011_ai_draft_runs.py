"""AI runs record the team member a draft was written for

Revision ID: 0011
Revises: 0010
Created: 2026-12-06 00:00:00

Staff drafts (POST /ai/conversations/{id}/draft) act as a team member; `acting_user_id` says who.
Null for customer replies and background work.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("acting_user_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_runs", "acting_user_id")
