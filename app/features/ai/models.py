from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class TenantAiSettings(Base):
    """Per-workspace AI configuration (the .NET TenantAiPromptTemplate + AI preferences).

    Keyed by tenant id, so it is always read with `db.get(TenantAiSettings, tenant_id)`.
    """

    __tablename__ = "tenant_ai_settings"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    assistant_name: Mapped[str] = mapped_column(String(100), default="AI Assistant")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    # Model provider (app/features/ai/llm.py); null = the server's AI_PROVIDER.
    provider: Mapped[str | None] = mapped_column(String(20), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    effort: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Input + output tokens per calendar month (UTC). Null = use the server default.
    monthly_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # USD per calendar month; null: AI_DEFAULT_MONTHLY_COST_LIMIT_USD. Needs a price for the model.
    monthly_cost_limit_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RunPurpose:
    REPLY = "reply"  # answering a conversation
    KNOWLEDGE_OCR = "knowledge_ocr"  # reading scanned PDF pages of a knowledge document
    KNOWLEDGE_CONTEXT = "knowledge_context"  # writing contextual-retrieval context for chunks
    KNOWLEDGE_EVAL = "knowledge_eval"  # answering and grading evaluation questions
    DRAFT = "draft"  # a reply drafted for a staff member, acting as them
    SUBAGENT = "subagent"  # a workspace subagent called as a tool by another run (parent_run_id)
    WORKFLOW = "workflow"  # an AI step of a workflow run (workflow_run_id)


class ProviderPurpose:
    """Non-Claude AI usage (Voyage), tracked for visibility but not counted against the token limit."""

    EMBEDDING = "embedding"
    RERANK = "rerank"


class AiRun(TenantOwned, Base):
    """One AI run made for a workspace: token usage and tool calls, for the activity panel and budgets.

    Most runs are conversation replies. Other work billed to the workspace's AI budget (reading
    scanned knowledge pages) has no conversation and says what it was in `purpose`.
    """

    __tablename__ = "ai_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True, nullable=True
    )
    purpose: Mapped[str] = mapped_column(String(30), default=RunPurpose.REPLY, server_default=RunPurpose.REPLY)
    provider: Mapped[str | None] = mapped_column(String(20), nullable=True)  # null on runs before 0013
    model: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30))  # completed | refused | error | budget_exceeded
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # What the token budget counts: output plus input weighted the way the provider bills cache
    # reads and writes, halved for batches (llm.billed_tokens).
    billed_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)  # null: model has no price
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    model_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    finish: Mapped[str | None] = mapped_column(String(20), nullable=True)  # last normalised finish reason
    # Timed steps: {"kind": "model" | "tool" | "approval", "ms", ...} (graph.AgentRun.steps).
    steps: Mapped[list] = mapped_column(JSON, default=list)
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The staff member a staff run (a draft) acted for; None for customer runs and background work.
    acting_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The run whose tool call started this one (subagent runs). Not a foreign key: runs are
    # trimmed by age, and a child may outlive the row of its parent.
    parent_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # The workflow run whose AI step this is (app/features/workflows). Not a foreign key, as above.
    workflow_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AiToolRule(TenantOwned, Base):
    """A workspace's access rule for one AI tool in staff runs. No row, or `restricted` false: every
    member with the tool's permissions may use it. Restricted: only `ai.manage` holders and the
    roles and members granted access (roles.models.AccessGrant, resource type ai_tool)."""

    __tablename__ = "ai_tool_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "tool_name", name="uq_ai_tool_rules_tenant_tool"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tool_name: Mapped[str] = mapped_column(String(64))
    restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AiProviderUsage(TenantOwned, Base):
    """Daily totals of embedding and reranking tokens (Voyage), one row per day, purpose and model.

    Kept apart from AiRun because these are other providers' tokens at other prices: they show up
    in GET /ai/usage but don't count against the workspace's Claude token limit.
    """

    __tablename__ = "ai_provider_usage"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    day: Mapped[date] = mapped_column(Date)
    purpose: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(100))
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "day", "purpose", "model", name="uq_ai_provider_usage_day"),)


class AiGraphCheckpoint(TenantOwned, Base):
    """A saved state of a paused agent run (LangGraph checkpoint), e.g. while a refund waits for
    staff approval. Thread id is `run:<AiRun id>`. Written by checkpoints.TenantCheckpointer."""

    __tablename__ = "ai_graph_checkpoints"
    __table_args__ = (
        UniqueConstraint("thread_id", "checkpoint_ns", "checkpoint_id", name="uq_ai_graph_checkpoints_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(255), default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64))
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checkpoint_type: Mapped[str] = mapped_column(String(20))
    checkpoint: Mapped[bytes] = mapped_column(LargeBinary)
    metadata_type: Mapped[str] = mapped_column(String(20))
    checkpoint_metadata: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AiGraphWrite(TenantOwned, Base):
    """A pending write of a checkpoint (a task's output, or an interrupt) not yet applied."""

    __tablename__ = "ai_graph_writes"
    __table_args__ = (
        UniqueConstraint(
            "thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx", name="uq_ai_graph_writes_task_idx"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(255), default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64))
    task_id: Mapped[str] = mapped_column(String(64))
    task_path: Mapped[str] = mapped_column(String(255), default="")
    idx: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(100))
    value_type: Mapped[str] = mapped_column(String(20))
    value: Mapped[bytes] = mapped_column(LargeBinary)
