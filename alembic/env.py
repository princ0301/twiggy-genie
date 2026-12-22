from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import text

from backend.config import get_settings
from backend.db import build_engine
from backend.models import Base, SCHEMA

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    settings = get_settings()
    url = settings.migration_database_url or settings.database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        version_table_schema=SCHEMA,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        context.run_migrations()


def run_migrations_online() -> None:
    settings = get_settings()
    migration_settings = settings.model_copy(
        update={"database_url": settings.migration_database_url or settings.database_url}
    )
    connectable = build_engine(migration_settings)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table_schema=SCHEMA,
            compare_type=True,
        )
        with context.begin_transaction():
            connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
