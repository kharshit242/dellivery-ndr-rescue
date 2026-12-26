from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from app.config import get_settings
from app.db.models import Base
from app.db.session import _prepare_db_config
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_engine_config() -> tuple[str, dict]:
    db_url, kwargs = _prepare_db_config(get_settings().database_url)
    # Reuse SSL/connect_args normalization while keeping NullPool for migration runs (AUD-46)
    migration_kwargs = {"poolclass": pool.NullPool}
    if "connect_args" in kwargs:
        migration_kwargs["connect_args"] = kwargs["connect_args"]
    return db_url, migration_kwargs


def run_migrations_offline() -> None:
    db_url, _ = _get_engine_config()
    context.configure(
        url=db_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    db_url, engine_kwargs = _get_engine_config()
    connectable = create_async_engine(db_url, **engine_kwargs)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
