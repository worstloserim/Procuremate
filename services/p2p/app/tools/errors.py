"""PurchaseError: a refusal in the purchase flow (stages 1 to 4) or on a ticket.

It has the same shape as MasterDataError (status, code, message, details), so the existing error handler in
app/api/errors.py answers it with the usual {code, message, request_id, details}.

keep=True: the refusal itself must be recorded (for example p2p.check_failed, section 13), so the route
COMMITS what was written before raising (only the audit event and the status change). keep=False: roll back.
"""
from collections.abc import Awaitable
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from app.masterdata.service import MasterDataError

R = TypeVar("R")


class PurchaseError(MasterDataError):
    def __init__(self, status: int, code: str, message: str, *, details: dict | None = None,
                 keep: bool = False) -> None:
        super().__init__(status, code, message, details=details)
        self.keep = keep


async def commit_or_keep(session: AsyncSession, call: Awaitable[R]) -> R:
    """Run one purchase / ticket step and commit ONCE. A PurchaseError with keep=True commits the audit event
    written before the refusal; any other error commits nothing (the session is rolled back)."""
    try:
        result = await call
    except PurchaseError as error:
        if error.keep:
            await session.commit()
        else:
            await session.rollback()
        raise
    await session.commit()
    return result
