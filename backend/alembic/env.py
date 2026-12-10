"""Alembic migration environment, configured for the async (aiosqlite) engine.

The database URL comes from ``app.config.settings`` (``MIDINERO_DATABASE_URL``)
so migrations and the application always share one source of truth.

``render_as_batch`` is on because the target is SQLite (#0303): SQLite cannot
``ALTER COLUMN`` or drop a constraint, and Alembic's batch mode recreates the
table instead. Batch mode recreates from the *reflected* definition, so a future
revision that alters a column must be reviewed for what the reflection does not
carry — which is why ``tests/test_migrations.py`` compares the migrated schema
back against ``Base.metadata``.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# Importing ``app.models`` is what populates ``Base.metadata``; without it
# autogenerate compares the database against an empty schema and writes a
# revision that drops everything.
from app import models
from app.config import settings
from app.db import Base, configure_sqlite_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_name(name: str | None, type_: str, parent_names: object) -> bool:
    """Leave the FTS5 table and its shadow tables out of autogenerate (#0327)."""
    return not (type_ == "table" and models.is_memory_fts_table(name))


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emit SQL, no DB connection)."""
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations against a live connection on the async engine."""
    connectable = configure_sqlite_engine(
        async_engine_from_config(
            {"sqlalchemy.url": settings.database_url},
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    ``config.attributes["connection"]`` is set by :mod:`app.migrate` so the
    upgrade runs on the connection it already opened. Every other caller — the
    CLI, the reset scripts — passes nothing and gets its own engine.
    """
    provided = config.attributes.get("connection")
    if provided is not None:
        do_run_migrations(provided)
        return
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
