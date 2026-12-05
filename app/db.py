import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


class SchemaNotManagedError(RuntimeError):
    pass


def _upgrade(sync_conn, revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    tables = set(inspect(sync_conn).get_table_names())
    if "alembic_version" not in tables and "tenants" in tables:
        # Tables made by the old create_all startup: running 0001 would fail on "already exists".
        raise SchemaNotManagedError(
            "The database has tables but no Alembic version. If its schema is current, run "
            "`uv run alembic stamp head` once; otherwise recreate the database."
        )
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["connection"] = sync_conn  # migrations/env.py uses this connection
    command.upgrade(cfg, revision)


async def run_migrations(revision: str = "head") -> None:
    """Apply Alembic migrations in-process (same as `uv run alembic upgrade head`)."""
    async with engine.begin() as conn:
        await conn.run_sync(_upgrade, revision)


async def init_db() -> None:
    """On startup: migrate when DB_AUTO_MIGRATE is on (the default, handy for development).

    With several workers or a release pipeline, turn it off and run `uv run alembic upgrade head`
    as a deploy step instead, so migrations run once and not on every process start.
    """
    if get_settings().db_auto_migrate:
        await run_migrations()


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
