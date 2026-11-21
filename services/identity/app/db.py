import asyncio
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.settings import Settings, get_settings



def build_engine(settings: Settings) -> AsyncEngine:
    """Create the connection pool. This does not connect yet; the first query does."""
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args={
            # Applied by PostgreSQL to every connection this pool opens.
            "server_settings": {
                "statement_timeout": str(settings.db_statement_timeout_ms),
                "application_name": settings.service_name,
            }
        },
    )


# One engine and one session factory for the running service.
engine: AsyncEngine = build_engine(get_settings())
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, always closed afterwards."""
    async with SessionLocal() as session:
        yield session


async def ping_database(db_engine: AsyncEngine, timeout_s: float = 2.0) -> None:
    """Readiness check: returns if PostgreSQL answers SELECT 1, raises otherwise.

    Follows the ff_observability health contract: success returns nothing,
    failure raises. The health router does the catching and logging.
    """

    async def _ping() -> None:
        async with db_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    await asyncio.wait_for(_ping(), timeout_s)