import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app import (
    account_models,  # noqa: F401
    field_models,  # noqa: F401
    fleet_models,  # noqa: F401
    impound_models,  # noqa: F401
    job_models,  # noqa: F401
    models,  # noqa: F401
    notice_models,  # noqa: F401
    payment_models,  # noqa: F401
    pricing_models,  # noqa: F401
    web_request_models,  # noqa: F401
)
from app.config_check import ConfigError, is_strict
from app.db import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
# Migrations run as the schema-owning migrator role (ADR-0007 Phase 1). DATABASE_URL is
# the unprivileged runtime role, so it is only a fallback for single-role local setups.
database_url = os.getenv("MIGRATION_DATABASE_URL") or os.getenv("DATABASE_URL")
# Staging and production migrate only with an explicit migrator URL: never the
# alembic.ini development fallback, and never the runtime role (issue #57).
if is_strict() and not os.getenv("MIGRATION_DATABASE_URL"):
    raise ConfigError("MIGRATION_DATABASE_URL must be set to migrate in staging or production.")
if database_url:
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
