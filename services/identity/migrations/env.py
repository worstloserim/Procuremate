import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.models import Base
from app.settings import get_settings

# alembic.ini padhne wala object
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)   # alembic.ini ki logging settings lagao

# Alembic ko batao: "yeh hain hamari tables"
target_metadata = Base.metadata


def database_url() -> str:
    """DB address .env se, wahi jo service use karti hai."""
    return get_settings().database_url.get_secret_value()


def run_migrations_offline() -> None:
    """Bina DB se jude sirf SQL text banana (kabhi review ke liye kaam aata hai)."""
    context.configure(
        url=database_url(),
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
        compare_type=True,   # column ka type badle toh bhi pakdo
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Asli DB se judke migrations chalana."""
    # Apna alag engine: na pool (NullPool), na 5 second ka statement_timeout.
    # Migration kabhi lambi chal sakti hai, use beech mein nahi katna chahiye.
    engine = create_async_engine(database_url(), poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())