"""Alembic migrations stay in step with the SQLAlchemy models.

The session fixture already builds the test database with `alembic upgrade head`, so every other
test runs on the migrated schema. These tests catch the two ways that goes wrong later.
"""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext

from app.db import ALEMBIC_INI, Base, engine


def _ignore_alembic_bookkeeping(obj, name, type_, reflected, compare_to):
    return not (type_ == "table" and name == "alembic_version")


async def test_models_changed_without_a_migration_fail():
    """If this fails, run `uv run alembic revision --autogenerate -m "<what changed>"` and review it."""

    def diff(sync_conn):
        ctx = MigrationContext.configure(
            sync_conn, opts={"compare_server_default": True, "include_object": _ignore_alembic_bookkeeping}
        )
        return compare_metadata(ctx, Base.metadata)

    async with engine.connect() as conn:
        assert await conn.run_sync(diff) == []


async def test_migrations_downgrade_and_upgrade_cleanly():
    def round_trip(sync_conn):
        cfg = Config(str(ALEMBIC_INI))
        cfg.attributes["connection"] = sync_conn
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")

    async with engine.begin() as conn:
        await conn.run_sync(round_trip)
