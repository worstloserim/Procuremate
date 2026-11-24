"""Knowledge housekeeping: remove outbox rows 7 days after they were sent (unsent rows are never deleted)
and llm_usage rows after LLM_USAGE_RETENTION_MONTHS (default 13).

Run from services\\knowledge:
    python -m app.jobs housekeeping [--dry-run] [--days-ahead N]
"""
import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ff_observability.logging_setup import setup_logging
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import usage
from app.db import SessionLocal, engine
from app.models import OutboxEvent
from app.settings import get_settings

log = logging.getLogger("knowledge.jobs")
OUTBOX_PURGE_DAYS = 7


async def purge_outbox(session: AsyncSession, now: datetime, *, dry_run: bool = False) -> int:
    cutoff = now - timedelta(days=OUTBOX_PURGE_DAYS)
    condition = (OutboxEvent.sent_at.is_not(None), OutboxEvent.sent_at < cutoff)
    if dry_run:
        return await session.scalar(select(func.count()).select_from(OutboxEvent).where(*condition)) or 0
    return (await session.execute(delete(OutboxEvent).where(*condition))).rowcount or 0


async def housekeeping(now: datetime, *, dry_run: bool = False) -> dict:
    async with SessionLocal() as session:
        counts = {"outbox_rows_deleted": await purge_outbox(session, now, dry_run=dry_run),
                  "llm_usage_rows_deleted": await usage.purge(session, now, dry_run=dry_run),
                  "dry_run": dry_run}
        await (session.rollback() if dry_run else session.commit())
    log.info("housekeeping_finished", extra=counts)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.jobs")
    parser.add_argument("job", choices=["housekeeping"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--days-ahead", type=int, default=0, help="demo: pretend it is N days later")
    args = parser.parse_args()
    s = get_settings()
    setup_logging(s.service_name, s.log_level)
    now = datetime.now(timezone.utc) + timedelta(days=args.days_ahead)

    async def run() -> None:
        try:
            print(await housekeeping(now, dry_run=args.dry_run))
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
