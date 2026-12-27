import os
import sys
from logging.config import fileConfig

# Add project root directory to the Python search path before importing app modules.
sys.path.insert(
    0,
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")),
)

import asyncio

from alembic import context
from app.core.config import settings
from app.db.base import Base
from app.db.session import engine

# Import model modules so every mapped table is registered on Base.metadata.
from app.db.models.user import User  # noqa: F401
from app.db.models.conversation import ChatConversation, ChatMessage  # noqa: F401
from app.db.models.memory import MemoryEntry  # noqa: F401


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Keep offline migrations aligned with the same environment-configured database
# used by the application's async engine. Escape '%' for ConfigParser.
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL.replace("%", "%%"))


def run_migrations_offline() -> None:
    """Run migrations without creating a database connection."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations using the application's environment-configured engine."""

    async def run_async():
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)

    asyncio.run(run_async())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
