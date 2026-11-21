
import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import text

from app.db import build_engine, ping_database
from app.settings import get_settings

from app.db import build_engine, ping_database
from app.settings import get_settings


# A fresh engine per test. asyncpg connections belong to one event loop,
# and each test gets its own loop, so tests must not share the pool.
@pytest_asyncio.fixture
async def engine():
    eng = build_engine(get_settings())
    yield eng
    await eng.dispose()


@pytest.mark.asyncio
async def test_connects_as_identity_role(engine):
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT current_user, current_database()"))).one()
    assert tuple(row) == ("ff_identity", "ff_identity_db")


@pytest.mark.asyncio
async def test_statement_timeout_is_applied(engine):
    async with engine.connect() as conn:
        value = (await conn.execute(text("SHOW statement_timeout"))).scalar_one()
    assert value == "5s"


@pytest.mark.asyncio
async def test_ping_succeeds_when_database_is_up(engine):
    await ping_database(engine)  # if this raises, the test fails


@pytest.mark.asyncio
async def test_ping_raises_when_database_is_down():
    # Port 1: nothing listens there, so the connection must fail.
    bad = get_settings().model_copy(
        update={"database_url": SecretStr(
            "postgresql+asyncpg://ff_identity:admin@localhost:1/ff_identity_db"
        )}
    )
    eng = build_engine(bad)
    try:
        with pytest.raises(Exception):
            await ping_database(eng, timeout_s=1.0)
    finally:
        await eng.dispose()


def test_password_hidden_in_settings():
    assert "admin" not in repr(get_settings())