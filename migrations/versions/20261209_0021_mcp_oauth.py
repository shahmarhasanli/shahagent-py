"""MCP servers can sign in with OAuth: client, endpoints, encrypted tokens and pending sign-in

Revision ID: 0021
Revises: 0020
Created: 2026-12-09 10:00:00

`oauth_client_secret`, `oauth_tokens` and `oauth_pending` hold encrypted values (app/core/secrets.py).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("oauth_client_id", "oauth_client_secret", "oauth", "oauth_tokens", "oauth_pending")


def upgrade() -> None:
    op.add_column("mcp_servers", sa.Column("oauth_client_id", sa.String(length=500), nullable=True))
    op.add_column("mcp_servers", sa.Column("oauth_client_secret", sa.Text(), nullable=True))
    op.add_column("mcp_servers", sa.Column("oauth", sa.JSON(), nullable=True))
    op.add_column("mcp_servers", sa.Column("oauth_tokens", sa.Text(), nullable=True))
    op.add_column("mcp_servers", sa.Column("oauth_pending", sa.Text(), nullable=True))


def downgrade() -> None:
    for column in reversed(_COLUMNS):
        op.drop_column("mcp_servers", column)
