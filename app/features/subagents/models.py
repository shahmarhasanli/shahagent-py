from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class ArgumentMode:
    FORWARD = "forward"  # the main AI writes one request in plain words
    STRUCTURED = "structured"  # the main AI fills in named parameters

    ALL = (FORWARD, STRUCTURED)


class Subagent(TenantOwned, Base):
    """A helper agent the main AI calls as one tool (ShahAgent-BE `AiToolOrchestrator`): its own
    instructions, model and tools. Its tools are used only through it while it is offered."""

    __tablename__ = "subagents"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_subagents_tenant_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    # The tool name the AI sees (agent_<slug>): unique among the workspace's tools, at most 36
    # characters (access rules store it). It stays when the display name changes.
    name: Mapped[str] = mapped_column(String(36))
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")  # what the main AI reads
    instructions: Mapped[str] = mapped_column(Text, default="")  # the subagent's own system prompt
    tool_names: Mapped[list] = mapped_column(JSON, default=list)  # its tools; each in one subagent only
    argument_mode: Mapped[str] = mapped_column(String(20), default=ArgumentMode.FORWARD)
    parameters: Mapped[list] = mapped_column(JSON, default=list)  # [{name, description, required}]
    provider: Mapped[str | None] = mapped_column(String(20), nullable=True)  # null: the workspace's
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)  # "provider:model"; null: the workspace's
    effort: Mapped[str | None] = mapped_column(String(10), nullable=True)
    max_tool_calls: Mapped[int] = mapped_column(Integer, default=6)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timeout_s: Mapped[int] = mapped_column(Integer, default=60)
    read_only: Mapped[bool] = mapped_column(Boolean, default=True)  # all its tools only read
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    use_cases: Mapped[list] = mapped_column(JSON, default=list)  # customer, staff
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
