"""model provider per workspace and per AI run

Revision ID: 0013
Revises: 0012
Created: 2026-12-06 09:00:00

`tenant_ai_settings.provider` picks the workspace's model provider (null: the server's
AI_PROVIDER). `ai_runs.provider` records which provider served a run; older runs stay null.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tenant_ai_settings", sa.Column("provider", sa.String(length=20), nullable=True))
    op.add_column("ai_runs", sa.Column("provider", sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_runs", "provider")
    op.drop_column("tenant_ai_settings", "provider")
