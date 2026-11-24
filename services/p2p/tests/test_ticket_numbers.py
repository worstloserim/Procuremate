import re

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.settings import get_settings
from app.tickets.numbers import format_ticket_number, next_ticket_number

PATTERN = re.compile(r"^RT\d{7}$")


def test_format():
    assert format_ticket_number(1) == "RT0000001"
    assert format_ticket_number(42) == "RT0000042"
    assert format_ticket_number(9_999_999) == "RT9999999"
    for bad in (0, -1, 10_000_000):
        with pytest.raises(ValueError):
            format_ticket_number(bad)


@pytest.mark.asyncio
async def test_sequence_gives_rt_numbers_in_order(session):
    first = await next_ticket_number(session)
    second = await next_ticket_number(session)
    assert PATTERN.match(first) and PATTERN.match(second)
    assert int(second[2:]) == int(first[2:]) + 1


@pytest.mark.asyncio
async def test_rollback_leaves_a_gap_and_the_number_is_never_reused():
    # Note: this test really uses up a few numbers in the dev database. That is the design: gaps are fine.
    engine = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as s:
            lost = await next_ticket_number(s)
            await s.rollback()                # the ticket that would use `lost` is never saved
        async with AsyncSession(engine) as s:
            after = await next_ticket_number(s)
            await s.rollback()
        assert int(after[2:]) > int(lost[2:]), "a rolled-back number must not come back"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sequence_never_cycles(session):
    row = (await session.execute(text(
        "SELECT cycle, max_value FROM pg_sequences WHERE sequencename = 'rt_ticket_seq'"))).one()
    assert row.cycle is False and row.max_value == 9_999_999
