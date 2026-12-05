"""new knowledge documents are internal (staff only) by default

Revision ID: 0007
Revises: 0006
Created: 2026-12-05 22:00:00

Matches ShahAgent-BE: a document reaches customers only when someone chooses that. Existing
documents keep their visibility.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("knowledge_documents", "visibility", server_default="internal")


def downgrade() -> None:
    op.alter_column("knowledge_documents", "visibility", server_default="customer_safe")
