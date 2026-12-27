from alembic import context
from sqlalchemy import create_engine, pool

import text2sql.agent.records  # noqa: F401
import text2sql.conversation.feedback  # noqa: F401
import text2sql.evaluation.models  # noqa: F401
import text2sql.graph.records  # noqa: F401
import text2sql.metadata.catalog.models  # noqa: F401  (registers Spec 02 tables on Base.metadata)
import text2sql.security.audit  # noqa: F401
import text2sql.security.records  # noqa: F401
import text2sql.semantic.records  # noqa: F401
from text2sql.core.config import get_settings
from text2sql.db.models import Base
from text2sql.observability.logging import configure_logging

config = context.config
target_metadata = Base.metadata

if config.attributes.get("configure_logging", True):
    configure_logging(get_settings().log_level)


def _database_url() -> str:
    return get_settings().system_db_url.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
