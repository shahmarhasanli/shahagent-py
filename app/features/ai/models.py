from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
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
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    effort: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Input + output tokens per calendar month (UTC). Null = use the server default.
    monthly_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RunPurpose:
    REPLY = "reply"  # answering a conversation
    KNOWLEDGE_OCR = "knowledge_ocr"  # reading scanned PDF pages of a knowledge document


class AiRun(TenantOwned, Base):
    """One Claude call made for a workspace: token usage and tool calls, for the activity panel and budgets.

    Most runs are conversation replies. Other work billed to the workspace's AI budget (reading
    scanned knowledge pages) has no conversation and says what it was in `purpose`.
    """

    __tablename__ = "ai_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True, nullable=True
    )
    purpose: Mapped[str] = mapped_column(String(30), default=RunPurpose.REPLY, server_default=RunPurpose.REPLY)
    model: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30))  # completed | refused | error | budget_exceeded
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
