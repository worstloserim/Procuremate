"""Identity housekeeping (design: Database maintenance).

Run from services\\identity:   python -m app.jobs housekeeping
"""
import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ff_observability.logging_setup import setup_logging
from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, engine
from app.models import OutboxEvent, RefreshToken
from app.settings import get_settings

log = logging.getLogger("identity.jobs")


async def purge_refresh_tokens(session: AsyncSession, now: datetime) -> int:
    """Expired, used or revoked refresh tokens older than REFRESH_TOKEN_PURGE_DAYS."""
    cutoff = now - timedelta(days=get_settings().refresh_token_purge_days)
    result = await session.execute(
        delete(RefreshToken).where(or_(
            RefreshToken.expires_at < cutoff,
            RefreshToken.used_at < cutoff,
            RefreshToken.revoked_at < cutoff,
        ))
    )
    return result.rowcount or 0


async def purge_outbox(session: AsyncSession, now: datetime) -> int:
    """Outbox rows already sent, older than OUTBOX_PURGE_DAYS."""
    cutoff = now - timedelta(days=get_settings().outbox_purge_days)
    result = await session.execute(
        delete(OutboxEvent).where(OutboxEvent.sent_at.is_not(None), OutboxEvent.sent_at < cutoff)
    )
    return result.rowcount or 0


async def housekeeping(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    async with SessionLocal() as session:
        counts = {
            "refresh_tokens_deleted": await purge_refresh_tokens(session, now),
            "outbox_rows_deleted": await purge_outbox(session, now),
        }
        await session.commit()
    log.info("housekeeping_finished", extra=counts)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.jobs")
    parser.add_argument("job", choices=["housekeeping"])
    parser.add_argument("--days-ahead", type=int, default=0, help="demo: pretend it is N days later")
    args = parser.parse_args()
    s = get_settings()
    setup_logging(s.service_name, s.log_level)
    now = datetime.now(timezone.utc) + timedelta(days=args.days_ahead)

    async def run() -> None:
        try:
            print(await housekeeping(now))
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
