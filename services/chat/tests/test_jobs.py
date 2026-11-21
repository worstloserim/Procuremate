import gzip
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.jobs import archive_inactive, cold_file, move_to_cold_storage, purge_outbox, read_cold_file
from app.models import Conversation, Message, OutboxEvent

NOW = datetime.now(timezone.utc)


async def make_chat(session, *, status="active", last=NOW, archived_at=None, title="Test chat"):
    user_id = uuid.uuid4()
    c = Conversation(user_id=user_id, title=title, status=status, last_message_at=last, archived_at=archived_at)
    session.add(c)
    await session.flush()
    session.add_all([
        Message(conversation_id=c.id, user_id=user_id, role="user", content="What is the travel limit?"),
        Message(conversation_id=c.id, user_id=user_id, role="assistant", content="It is 5000 [S1].",
                status="ANSWERED"),
    ])
    await session.flush()
    return c


@pytest.mark.asyncio
async def test_old_chat_is_archived_and_recent_chat_is_not(session):
    old = await make_chat(session, last=NOW - timedelta(days=31))
    recent = await make_chat(session, last=NOW - timedelta(days=2))

    assert await archive_inactive(session, NOW) >= 1
    await session.refresh(old)
    await session.refresh(recent)
    assert (old.status, recent.status) == ("archived", "active")
    assert old.archived_at is not None
    events = (await session.scalars(select(OutboxEvent.payload).where(
        OutboxEvent.event_type == "conversation.archived"))).all()
    assert {"conversation_id": str(old.id)} in events


@pytest.mark.asyncio
async def test_dry_run_changes_nothing(session):
    old = await make_chat(session, last=NOW - timedelta(days=31))
    assert await archive_inactive(session, NOW, dry_run=True) >= 1
    await session.refresh(old)
    assert old.status == "active"


@pytest.mark.asyncio
async def test_archived_chat_goes_to_cold_storage_file(session, tmp_path):
    c = await make_chat(session, status="archived", last=NOW - timedelta(days=220),
                        archived_at=NOW - timedelta(days=190), title="Old travel chat")
    young = await make_chat(session, status="archived", last=NOW - timedelta(days=40),
                            archived_at=NOW - timedelta(days=10))
    path = cold_file(tmp_path, c)

    assert await move_to_cold_storage(session, NOW, tmp_path) >= 1
    assert path.exists()
    data = read_cold_file(path)
    assert data["conversation"]["title"] == "Old travel chat"
    assert [m["role"] for m in data["messages"]] == ["user", "assistant"]
    assert await session.get(Conversation, c.id) is None  # rows removed
    assert (await session.scalars(select(Message).where(Message.conversation_id == c.id))).all() == []
    assert await session.get(Conversation, young.id) is not None  # only 10 days archived: stays


@pytest.mark.asyncio
async def test_cold_storage_dry_run_writes_no_file(session, tmp_path):
    c = await make_chat(session, status="archived", archived_at=NOW - timedelta(days=190))
    assert await move_to_cold_storage(session, NOW, tmp_path, dry_run=True) >= 1
    assert not cold_file(tmp_path, c).exists()
    assert await session.get(Conversation, c.id) is not None


@pytest.mark.asyncio
async def test_only_sent_outbox_rows_are_purged(session):
    sent = OutboxEvent(event_type="test.sent", payload={}, sent_at=NOW - timedelta(days=8))
    unsent = OutboxEvent(event_type="test.unsent", payload={}, occurred_at=NOW - timedelta(days=60))
    session.add_all([sent, unsent])
    await session.flush()
    assert await purge_outbox(session, NOW) >= 1
    left = (await session.scalars(select(OutboxEvent.event_type).where(
        OutboxEvent.event_type.in_(["test.sent", "test.unsent"])))).all()
    assert left == ["test.unsent"]
