"""Ticket numbers from database sequences (section 5):
  RT + 7 digits from rt_ticket_seq    (RT0000001, RT0000002, ...)  the requester's ticket
  PT + 7 digits from proc_ticket_seq  (PT0000001, ...)             procurement ticket (owner decision, 24 Nov)

A sequence value is never given out twice, even when the transaction that took it rolls back.
So a rollback leaves a gap (RT0000005 may be missing), but a number is never reused (section 5)."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

PREFIX = "RT"
PROCUREMENT_PREFIX = "PT"
DIGITS = 7
_SEQUENCES = {PREFIX: "rt_ticket_seq", PROCUREMENT_PREFIX: "proc_ticket_seq"}


def format_ticket_number(n: int, prefix: str = PREFIX) -> str:
    if not 1 <= n < 10**DIGITS:
        raise ValueError(f"ticket number out of range: {n}")
    return f"{prefix}{n:0{DIGITS}d}"


async def next_ticket_number(session: AsyncSession, prefix: str = PREFIX) -> str:
    sequence = _SEQUENCES[prefix]   # fixed names only, never user input
    n = (await session.execute(text(f"SELECT nextval('{sequence}')"))).scalar_one()
    return format_ticket_number(n, prefix)


async def next_procurement_number(session: AsyncSession) -> str:
    return await next_ticket_number(session, PROCUREMENT_PREFIX)
