"""Custom roles and who holds them. Base roles (owner, admin, agent) stay on Membership."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class WorkspaceRole(TenantOwned, Base):
    """A role the workspace defines ("Veterinarian", "Reception"). Carries extra permissions and
    can be named in access grants (restricted documents, later AI tools)."""

    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_roles_tenant_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(500), default="")
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)
    # An inactive role grants nothing (no permissions, no access) but keeps its assignments.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemberRole(TenantOwned, Base):
    __tablename__ = "member_roles"
    __table_args__ = (UniqueConstraint("user_id", "role_id", name="uq_member_roles_user_role"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role_id: Mapped[str] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"), index=True)


class BaseRolePermissions(TenantOwned, Base):
    """A workspace's own permissions for a base role. Only `agent` today: owners and admins always
    hold every permission. No row: roles.service.DEFAULT_AGENT_PERMISSIONS."""

    __tablename__ = "base_role_permissions"
    __table_args__ = (UniqueConstraint("tenant_id", "role", name="uq_base_role_permissions_tenant_role"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    role: Mapped[str] = mapped_column(String(20))
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ResourceType:
    """Kinds of items an access grant can open up. AI tools and modules come later."""

    KNOWLEDGE_DOCUMENT = "knowledge_document"
    AI_TOOL = "ai_tool"  # resource_id is the tool's name


class SubjectType:
    ROLE = "role"  # every member holding this custom role
    USER = "user"  # one member


class AccessGrant(TenantOwned, Base):
    """Lets a role or a member use one restricted item. An item with no grants is open only to
    those its module always lets in (for knowledge: the uploader and knowledge managers)."""

    __tablename__ = "access_grants"
    __table_args__ = (
        UniqueConstraint(
            "resource_type", "resource_id", "subject_type", "subject_id", name="uq_access_grants_resource_subject"
        ),
        Index("ix_access_grants_resource", "resource_type", "resource_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    resource_type: Mapped[str] = mapped_column(String(50))
    resource_id: Mapped[str] = mapped_column(String(36))
    subject_type: Mapped[str] = mapped_column(String(10))
    subject_id: Mapped[str] = mapped_column(String(36))
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
