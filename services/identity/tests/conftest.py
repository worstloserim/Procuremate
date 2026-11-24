import os

# Tests use their own service key, never the real one from .env.
# Environment variables win over .env files in pydantic-settings, so this value is used.
TEST_SERVICE_KEY = "test-internal-service-key"
os.environ["INTERNAL_SERVICE_KEY"] = TEST_SERVICE_KEY

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import build_engine
from app.main import app
from app.settings import get_settings


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest_asyncio.fixture
async def session():
    # Bada transaction test ke chaaron taraf. Andar ka har commit sirf ek savepoint hai.
    # Aakhir mein bada rollback: test ne commit kiya ho tab bhi DB saaf.
    engine = build_engine(get_settings())
    async with engine.connect() as connection:
        outer = await connection.begin()
        s = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield s
        finally:
            await s.close()
            await outer.rollback()
    await engine.dispose()