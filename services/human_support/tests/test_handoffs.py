import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import handoffs
from app.main import app
from app.models import HandoffEvent, HandoffRequest, OutboxEvent

AGENT_A, AGENT_B, EMPLOYEE = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


async def empty_queue(session):
    # only inside this test's transaction (rolled back at the end): real demo data is untouched
    await session.execute(text("UPDATE handoff_requests SET status = 'cancelled' WHERE status IN ('open','claimed')"))


async def new_request(session, question="What is the visa fee limit?", user=EMPLOYEE):
    h, created = await handoffs.create(
        session, request_id=uuid.uuid4(), conversation_id=uuid.uuid4(), user_id=user, question=question,
        chat_summary=None, recent_messages=[{"role": "user", "content": question}], reason="insufficient_evidence",
    )
    await session.flush()
    return h


@pytest.mark.asyncio
async def test_create_is_idempotent_on_request_id(session):
    rid = uuid.uuid4()
    kwargs = dict(request_id=rid, conversation_id=uuid.uuid4(), user_id=EMPLOYEE, question="Q", chat_summary=None,
                  recent_messages=[], reason="user_requested")
    first, created1 = await handoffs.create(session, **kwargs)
    second, created2 = await handoffs.create(session, **kwargs)
    assert (created1, created2) == (True, False) and first.id == second.id


@pytest.mark.asyncio
async def test_claim_gives_oldest_and_never_the_same_request_twice(session):
    await empty_queue(session)
    old = await new_request(session, "old question")
    await session.execute(text("UPDATE handoff_requests SET created_at = now() - interval '1 hour' WHERE id = :id"),
                          {"id": old.id})
    new = await new_request(session, "new question")
    a = await handoffs.claim_next(session, AGENT_A, 15)
    b = await handoffs.claim_next(session, AGENT_B, 15)
    assert (a.id, b.id) == (old.id, new.id)
    assert a.claimed_by == AGENT_A and a.status == "claimed"
    assert await handoffs.claim_next(session, AGENT_A, 15) is None  # queue empty


@pytest.mark.asyncio
async def test_expired_claim_returns_to_queue(session):
    await empty_queue(session)
    h = await new_request(session)
    await handoffs.claim_next(session, AGENT_A, 15)
    await session.execute(text("UPDATE handoff_requests SET claim_expires_at = now() - interval '1 minute' WHERE id = :id"),
                          {"id": h.id})
    queue = await handoffs.open_queue(session)
    assert h.id in [q.id for q in queue]
    events = (await session.scalars(select(HandoffEvent.event_type).where(HandoffEvent.handoff_id == h.id))).all()
    assert "lease_expired" in events


@pytest.mark.asyncio
async def test_reply_resolves_and_writes_the_outbox_event(session):
    await empty_queue(session)
    h = await new_request(session)
    await handoffs.claim_next(session, AGENT_A, 15)
    with pytest.raises(handoffs.HandoffError) as other:
        await handoffs.reply(session, h.id, AGENT_B, "not mine")
    assert other.value.status == 409
    await handoffs.reply(session, h.id, AGENT_A, "The visa fee is reimbursed in full.")
    await session.flush()
    await session.refresh(h)
    assert h.status == "resolved" and h.resolved_at is not None
    assert (await handoffs.reply_text(session, h.id))[0] == "The visa fee is reimbursed in full."
    payloads = (await session.scalars(select(OutboxEvent.payload).where(OutboxEvent.event_type == "handoff.resolved"))).all()
    assert any(p["handoff_id"] == str(h.id) and p["reply"].startswith("The visa fee") for p in payloads)


@pytest.mark.asyncio
async def test_release_and_cancel_rules(session):
    await empty_queue(session)
    h = await new_request(session)
    await handoffs.claim_next(session, AGENT_A, 15)
    await handoffs.release(session, h.id, AGENT_A)
    assert h.status == "open"
    with pytest.raises(handoffs.HandoffError):
        await handoffs.cancel(session, h.id, uuid.uuid4())   # someone else's request
    await handoffs.cancel(session, h.id, EMPLOYEE)
    assert h.status == "cancelled"


def test_endpoints_need_token_and_role():
    client = TestClient(app)
    assert client.get("/handoffs/queue").status_code == 401
    assert client.post("/handoffs/claim").status_code == 401
    body = {"request_id": str(uuid.uuid4()), "conversation_id": str(uuid.uuid4()), "question": "q",
            "reason": "user_requested"}
    assert client.post("/handoffs", json=body).status_code in (401, 403)   # no service key, no token
    assert client.get("/agent").status_code == 404   # old HTML agent page is removed
