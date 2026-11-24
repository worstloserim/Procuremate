"""RT + 7 digits from the database sequence rt_ticket_seq (RT0000001, RT0000002, ...).

A sequence value is never given out twice, even when the transaction that took it rolls back.
So a rollback leaves a gap (RT0000005 may be missing), but a number is never reused (section 5)."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

PREFIX = "RT"
DIGITS = 7


def format_ticket_number(n: int) -> str:
    if not 1 <= n < 10**DIGITS:
        raise ValueError(f"ticket number out of range: {n}")
    return f"{PREFIX}{n:0{DIGITS}d}"


async def next_ticket_number(session: AsyncSession) -> str:
    n = (await session.execute(text("SELECT nextval('rt_ticket_seq')"))).scalar_one()
    return format_ticket_number(n)
