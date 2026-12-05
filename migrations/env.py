"""Alembic environment: async SQLAlchemy, models loaded from the FEATURES list.

Two ways in:
- CLI (`uv run alembic upgrade head`): opens its own async engine from DATABASE_URL.
- In-process (app startup, tests): app.db.run_migrations passes a live connection in
  `config.attributes["connection"]`, so no second event loop is needed.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.db import Base
from app.features import load_models

load_models()
target_metadata = Base.metadata


def _include_object(obj, name, type_, reflected, compare_to):
    # Tables that exist in the database but not in the models (e.g. from the extension) are ignored.
    return not (type_ == "table" and reflected and compare_to is None)


def _configure(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=_include_object,
        compare_server_default=True,
    )


def _run(connection: Connection) -> None:
    _configure(connection)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            await conn.run_sync(_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(url=get_settings().database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
elif (connection := context.config.attributes.get("connection")) is not None:
    _run(connection)
else:
    if context.config.config_file_name:
        fileConfig(context.config.config_file_name)  # CLI only: don't override the app's logging
    asyncio.run(_run_async())
