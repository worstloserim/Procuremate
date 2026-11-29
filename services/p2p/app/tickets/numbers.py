"""Ticket numbers from database sequences (section 5):
  RT + 7 digits from rt_ticket_seq    (RT0000001, RT0000002, ...)  the requester's ticket
  PT + 7 digits from proc_ticket_seq  (PT0000001, ...)             procurement ticket (owner decision, 24 Nov)
  FT + 7 digits from ft_ticket_seq    (FT0000001, ...)             finance tracking ticket (P3.2, owner decision)
  EX + 7 digits from ex_ticket_seq    (EX0000001, ...)             exception ticket (P3.2, owner decision)

A sequence value is never given out twice, even when the transaction that took it rolls back.
So a rollback leaves a gap (RT0000005 may be missing), but a number is never reused (section 5)."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

PREFIX = "RT"
PROCUREMENT_PREFIX = "PT"
FINANCE_PREFIX = "FT"
EXCEPTION_PREFIX = "EX"
DIGITS = 7
_SEQUENCES = {PREFIX: "rt_ticket_seq", PROCUREMENT_PREFIX: "proc_ticket_seq", FINANCE_PREFIX: "ft_ticket_seq",
              EXCEPTION_PREFIX: "ex_ticket_seq"}
# ticket_type -> prefix
TYPE_PREFIX = {"rt": PREFIX, "procurement": PROCUREMENT_PREFIX, "finance_tracking": FINANCE_PREFIX,
               "exception": EXCEPTION_PREFIX}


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
