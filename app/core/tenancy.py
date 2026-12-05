"""Automatic workspace (tenant) isolation.

Every tenant-owned table mixes in `TenantOwned`. Once a session knows its tenant
(`session.info["tenant_id"]`, set by the request dependencies or `tenant_session()`):

- every ORM SELECT / UPDATE / DELETE touching a TenantOwned table gets
  `tenant_id = :current` added automatically (including `session.get()` and relationship loads)
- new rows get `tenant_id` stamped on flush; rows from another tenant can't be written

It fails closed: querying a TenantOwned table on a session with no tenant raises
`TenantScopeError`. The rare cross-tenant lookup (e.g. resolving a public widget key)
must opt out explicitly with `.execution_options(skip_tenant_filter=True)`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import ForeignKey, event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, mapped_column, with_loader_criteria

from app.core import observability

SKIP_TENANT_FILTER = "skip_tenant_filter"
_TENANT_KEY = "tenant_id"


class TenantOwned:
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)


class TenantScopeError(RuntimeError):
    pass


def set_session_tenant(session: AsyncSession | Session, tenant_id: str) -> None:
    current = session.info.get(_TENANT_KEY)
    if current is not None and current != tenant_id:
        raise TenantScopeError("Session is already bound to a different workspace")
    session.info[_TENANT_KEY] = tenant_id
    observability.tenant_id.set(tenant_id)  # on log lines from here on


def session_tenant(session: AsyncSession | Session) -> str | None:
    return session.info.get(_TENANT_KEY)


@asynccontextmanager
async def tenant_session(tenant_id: str) -> AsyncIterator[AsyncSession]:
    """A new DB session bound to one workspace (for background work)."""
    from app.db import SessionLocal

    async with SessionLocal() as session:
        set_session_tenant(session, tenant_id)
        yield session


def _touches_tenant_tables(state: ORMExecuteState) -> bool:
    return any(issubclass(m.class_, TenantOwned) for m in state.all_mappers)


@event.listens_for(Session, "do_orm_execute")
def _apply_tenant_filter(state: ORMExecuteState) -> None:
    if not (state.is_select or state.is_update or state.is_delete):
        return
    if state.execution_options.get(SKIP_TENANT_FILTER):
        return
    tenant_id = state.session.info.get(_TENANT_KEY)
    if tenant_id is None:
        # Lazy/relationship loads inherit their parent's scope; only top-level queries must be scoped.
        if not (state.is_column_load or state.is_relationship_load) and _touches_tenant_tables(state):
            raise TenantScopeError(
                "Query on a tenant-owned table without a workspace bound to the session. "
                "Use the request's tenant context, tenant_session(), or skip_tenant_filter explicitly."
            )
        return
    state.statement = state.statement.options(
        with_loader_criteria(TenantOwned, lambda cls: cls.tenant_id == tenant_id, include_aliases=True)
    )


@event.listens_for(Session, "before_flush")
def _stamp_and_guard_tenant(session: Session, _flush_context, _instances) -> None:
    tenant_id = session.info.get(_TENANT_KEY)
    for obj in session.new:
        if not isinstance(obj, TenantOwned):
            continue
        if obj.tenant_id is None:
            if tenant_id is None:
                raise TenantScopeError(f"Cannot insert {type(obj).__name__} without a workspace")
            obj.tenant_id = tenant_id
        elif tenant_id is not None and obj.tenant_id != tenant_id:
            raise TenantScopeError(f"Cannot insert {type(obj).__name__} into another workspace")
    if tenant_id is None:
        return
    for obj in list(session.dirty) + list(session.deleted):
        if isinstance(obj, TenantOwned) and obj.tenant_id != tenant_id:
            raise TenantScopeError(f"Cannot modify {type(obj).__name__} from another workspace")
