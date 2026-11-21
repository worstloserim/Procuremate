"""DB test fixture: every test runs inside one transaction that is rolled back at the end.
Code under test may commit; with create_savepoint that only releases a savepoint."""
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.settings import get_settings


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    async with engine.connect() as conn:
        outer = await conn.begin()
        s = AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
        try:
            yield s
        finally:
            await s.close()
            await outer.rollback()
    await engine.dispose()
