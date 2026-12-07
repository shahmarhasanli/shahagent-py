from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class StepKind:
    AI = "ai"  # the model works with instructions, a prompt and chosen tools
    TOOL = "tool"  # one tool (or subagent) is called directly, no model

    ALL = (AI, TOOL)


class RunStatus:
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    FINISHED = (COMPLETED, FAILED, CANCELLED)


class StepStatus:
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"  # its condition wasn't met


class RunTrigger:
    MANUAL = "manual"  # a team member pressed Run in the staff app
    API = "api"  # an outside system with a workspace API key (/api/v1)


class Workflow(TenantOwned, Base):
    """A reusable job a workspace builds in the staff app: the input it takes, steps run in order,
    and the output it returns (app/features/workflows/service.py runs it)."""

    __tablename__ = "workflows"
    __table_args__ = (UniqueConstraint("tenant_id", "slug", name="uq_workflows_tenant_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(60))  # how outside systems will name it
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    input_fields: Mapped[list] = mapped_column(JSON, default=list)  # [{name, type, required, description}]
    steps: Mapped[list] = mapped_column(JSON, default=list)  # [{key, name, kind, condition, on_error, ...}]
    output: Mapped[str] = mapped_column(Text, default="")  # a template; empty: the last step's output
    max_run_seconds: Mapped[int] = mapped_column(Integer, default=600)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkflowRun(TenantOwned, Base):
    """One run of a workflow, claimed from the queue by the worker (worker.py). Keeps a snapshot of
    the definition it ran, so its history stays readable after the workflow changes."""

    __tablename__ = "workflow_runs"
    __table_args__ = (
        Index("ix_workflow_runs_status_created", "status", "created_at"),
        # A retried API call with the same Idempotency-Key finds the run it started.
        UniqueConstraint("tenant_id", "api_key_id", "idempotency_key", name="uq_workflow_runs_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workflow_id: Mapped[str | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True, index=True
    )
    workflow_name: Mapped[str] = mapped_column(String(200))
    definition: Mapped[dict] = mapped_column(JSON, default=dict)  # input_fields, steps, output, max_run_seconds
    status: Mapped[str] = mapped_column(String(20), default=RunStatus.QUEUED)
    trigger: Mapped[str] = mapped_column(String(20), default=RunTrigger.MANUAL)
    started_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Set for runs an API key started (trigger "api"). Not a foreign key: the name stays readable
    # after the key is deleted.
    api_key_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    api_key_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    output: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps: Mapped[list] = mapped_column(JSON, default=list)  # one result per step that ran or was skipped
    billed_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
