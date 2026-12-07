"""MCP servers remember the catalog provider they were connected from

Revision ID: 0020
Revises: 0019
Created: 2026-12-09 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mcp_servers", sa.Column("catalog_provider_id", sa.String(length=50), nullable=True))


def downgrade() -> None:
    op.drop_column("mcp_servers", "catalog_provider_id")
