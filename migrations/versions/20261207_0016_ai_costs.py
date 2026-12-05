"""AI costs in USD and a monthly cost limit per workspace

Revision ID: 0016
Revises: 0015
Created: 2026-12-07 11:00:00

Costs come from the prices in AI_MODEL_PRICES (app/features/ai/pricing.py). Older runs have no
cost (null).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("cost_usd", sa.Numeric(14, 6), nullable=True))
    op.add_column("ai_provider_usage", sa.Column("cost_usd", sa.Numeric(14, 6), nullable=True))
    op.add_column("tenant_ai_settings", sa.Column("monthly_cost_limit_usd", sa.Numeric(12, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("tenant_ai_settings", "monthly_cost_limit_usd")
    op.drop_column("ai_provider_usage", "cost_usd")
    op.drop_column("ai_runs", "cost_usd")
