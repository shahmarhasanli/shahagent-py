"""Workflow runs record the API key that started them, and its Idempotency-Key

Revision ID: 0027
Revises: 0026
Created: 2026-12-12 09:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | Sequence[str] | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workflow_runs", sa.Column("api_key_id", sa.String(length=36), nullable=True))
    op.add_column("workflow_runs", sa.Column("api_key_name", sa.String(length=200), nullable=True))
    op.add_column("workflow_runs", sa.Column("idempotency_key", sa.String(length=200), nullable=True))
    op.create_index(op.f("ix_workflow_runs_api_key_id"), "workflow_runs", ["api_key_id"])
    op.create_unique_constraint(
        "uq_workflow_runs_idempotency", "workflow_runs", ["tenant_id", "api_key_id", "idempotency_key"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_workflow_runs_idempotency", "workflow_runs", type_="unique")
    op.drop_index(op.f("ix_workflow_runs_api_key_id"), table_name="workflow_runs")
    op.drop_column("workflow_runs", "idempotency_key")
    op.drop_column("workflow_runs", "api_key_name")
    op.drop_column("workflow_runs", "api_key_id")
