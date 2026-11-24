"""Chat retention jobs (design: archive after 30 days; archived chats readable 6 months, then cold storage;
llm_usage rows removed after LLM_USAGE_RETENTION_MONTHS, default 13).

Run from services\\chat:
    python -m app.jobs retention                 # do it
    python -m app.jobs retention --dry-run       # only count, change nothing
    python -m app.jobs retention --days-ahead 31 # demo: pretend it is 31 days later
"""
import argparse
import asyncio
import gzip
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ff_observability.logging_setup import setup_logging
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, engine
from app.events.publisher import publish
from app.llm import usage
from app.models import ROLE_RANK, Conversation, ConversationSummary, Message, MessageFeedback, OutboxEvent
from app.settings import get_settings

log = logging.getLogger("chat.jobs")


async def archive_inactive(session: AsyncSession, now: datetime, *, dry_run: bool = False) -> int:
    """Active chats with no message for ARCHIVE_AFTER_DAYS become archived (still readable)."""
    cutoff = now - timedelta(days=get_settings().archive_after_days)
    ids = (await session.scalars(
        select(Conversation.id).where(Conversation.status == "active", Conversation.last_message_at < cutoff)
    )).all()
    if ids and not dry_run:
        await session.execute(
            update(Conversation).where(Conversation.id.in_(ids)).values(status="archived", archived_at=now)
        )
        for conversation_id in ids:
            publish(session, "conversation.archived", conversation_id=str(conversation_id))
    return len(ids)


async def _export(session: AsyncSession, conversation: Conversation) -> dict:
    messages = (await session.scalars(
        select(Message).where(Message.conversation_id == conversation.id).order_by(Message.created_at, ROLE_RANK)
    )).all()
    summaries = (await session.scalars(
        select(ConversationSummary).where(ConversationSummary.conversation_id == conversation.id)
    )).all()
    message_ids = [m.id for m in messages]
    feedback = (await session.scalars(
        select(MessageFeedback).where(MessageFeedback.message_id.in_(message_ids))
    )).all() if message_ids else []
    return {
        "conversation": {"id": str(conversation.id), "user_id": str(conversation.user_id),
                         "title": conversation.title, "created_at": conversation.created_at.isoformat(),
                         "last_message_at": conversation.last_message_at.isoformat(),
                         "archived_at": conversation.archived_at.isoformat() if conversation.archived_at else None},
        "messages": [{"id": str(m.id), "role": m.role, "content": m.content, "status": m.status,
                      "citations": m.citations, "model": m.model, "request_id": m.request_id,
                      "created_at": m.created_at.isoformat()} for m in messages],
        "summaries": [{"content": s.content, "message_count": s.message_count,
                       "created_at": s.created_at.isoformat()} for s in summaries],
        "feedback": [{"message_id": str(f.message_id), "rating": f.rating, "comment": f.comment}
                     for f in feedback],
    }


def cold_file(cold_dir: Path, conversation: Conversation) -> Path:
    when = conversation.archived_at or conversation.last_message_at
    return cold_dir / "chat" / f"{when:%Y}" / f"{when:%m}" / f"{conversation.id}.json.gz"


async def move_to_cold_storage(
    session: AsyncSession, now: datetime, cold_dir: Path, *, dry_run: bool = False
) -> int:
    """Archived for COLD_AFTER_DAYS: write one compressed file, then remove the rows."""
    cutoff = now - timedelta(days=get_settings().cold_after_days)
    conversations = (await session.scalars(
        select(Conversation).where(Conversation.status == "archived", Conversation.archived_at < cutoff)
    )).all()
    if dry_run:
        return len(conversations)
    for conversation in conversations:
        data = await _export(session, conversation)
        path = cold_file(cold_dir, conversation)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            tmp.replace(path)  # whole file first, then the real name

        await asyncio.to_thread(write)
        await session.execute(delete(Conversation).where(Conversation.id == conversation.id))  # cascades
        publish(session, "conversation.cold_stored", conversation_id=str(conversation.id), file=path.name)
    return len(conversations)


async def purge_outbox(session: AsyncSession, now: datetime, *, dry_run: bool = False) -> int:
    """Only rows that were already sent. An unsent event is never deleted."""
    cutoff = now - timedelta(days=get_settings().outbox_purge_days)
    condition = (OutboxEvent.sent_at.is_not(None), OutboxEvent.sent_at < cutoff)
    if dry_run:
        return len((await session.scalars(select(OutboxEvent.id).where(*condition))).all())
    return (await session.execute(delete(OutboxEvent).where(*condition))).rowcount or 0


async def retention(now: datetime, *, dry_run: bool = False, cold_dir: Path | None = None) -> dict:
    cold_dir = cold_dir or get_settings().cold_storage_dir
    async with SessionLocal() as session:
        counts = {
            "archived": await archive_inactive(session, now, dry_run=dry_run),
            "moved_to_cold_storage": await move_to_cold_storage(session, now, cold_dir, dry_run=dry_run),
            "outbox_rows_deleted": await purge_outbox(session, now, dry_run=dry_run),
            "llm_usage_rows_deleted": await usage.purge(session, now, dry_run=dry_run),
            "dry_run": dry_run,
        }
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
    log.info("retention_finished", extra=counts)
    return counts


def read_cold_file(path: Path) -> dict:
    """For an auditor's request: open one cold-storage file."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.jobs")
    sub = parser.add_subparsers(dest="job", required=True)
    run = sub.add_parser("retention")
    run.add_argument("--dry-run", action="store_true", help="only count, change nothing")
    run.add_argument("--days-ahead", type=int, default=0, help="demo: pretend it is N days later")
    show = sub.add_parser("show-cold", help="print one cold-storage file")
    show.add_argument("conversation_id", type=uuid.UUID)
    args = parser.parse_args()
    s = get_settings()
    setup_logging(s.service_name, s.log_level)

    if args.job == "show-cold":
        matches = list((s.cold_storage_dir / "chat").rglob(f"{args.conversation_id}.json.gz"))
        if not matches:
            print("Not found in cold storage.")
            return
        data = read_cold_file(matches[0])
        print(json.dumps({"file": str(matches[0]), "title": data["conversation"]["title"],
                          "messages": len(data["messages"]), "first": data["messages"][:2]},
                         indent=2, ensure_ascii=False))
        return

    now = datetime.now(timezone.utc) + timedelta(days=args.days_ahead)

    async def go() -> None:
        try:
            print(await retention(now, dry_run=args.dry_run))
        finally:
            await engine.dispose()

    asyncio.run(go())


if __name__ == "__main__":
    main()
