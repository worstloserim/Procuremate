"""C1: the assigned agent stops a fresh RFQ (owner decision 29 Nov, closes Q8): then extend the old quote or close
the ticket. Supervisor called directly with the test session and a fake Identity; every test rolls back."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import PurchaseOrder, Reminder, Rfq, RfqVendor, Selection
from app.settings import get_settings
from app.supervisor import fresh_rfq as FRESH
from app.supervisor import finalise as FIN
from app.supervisor import purchase_order as PO
from app.tools.errors import PurchaseError
from tests.po_data import set_po_company
from tests.purchase_data import events, tag
from tests.test_finalise import build, recommended_world
from tests.test_rfq import mails, notes


async def fresh_world(session, identity, tmp_path, monkeypatch):
    """A finalised quote that expired before the PO: Raise PO again starts the fresh RFQ (round 2)."""
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=f"T{tag()}/{{FY}}/{{SEQ:5}}")
    _, best = await recommended_world(session, identity, w)
    for v in w.vendors:              # hold the PO first (no quote email), as test_po_replies does
        v.quote_email = None
    await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None)
    w.old = await session.scalar(select(Selection).where(Selection.rfq_id == w.rfq.id))
    assert w.old.status == "po_on_hold"
    w.old.quote_expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    w.old_vendor = next(v for v in w.vendors if v.id == w.old.vendor_id)
    for v in w.vendors:
        v.quote_email = v.quote_email or f"q.{v.vendor_code.lower()}@vendor.example"
    await session.flush()
    out = await PO.retry(session, identity, w.agent, w.ticket.ticket_number)
    assert out["action"] == "fresh_rfq"
    w.fresh = await session.scalar(select(Rfq).where(Rfq.ticket_id == w.ticket.id, Rfq.round == 2))
    assert w.fresh.purpose == "fresh_quotes" and w.fresh.status == "open"
    return w


async def due_timers(session, **where) -> list[Reminder]:
    query = select(Reminder).where(Reminder.status == "due")
    for key, value in where.items():
        query = query.where(getattr(Reminder, key) == value)
    return list((await session.scalars(query)).all())


async def refused(call) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await call
    return error.value


@pytest.mark.asyncio
async def test_stop_then_extend_the_old_quote_raises_the_po(session, identity, tmp_path, monkeypatch):
    w = await fresh_world(session, identity, tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    assert await due_timers(session, rfq_id=w.fresh.id)                     # the fresh RFQ's timers run
    out = await FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, "Vendor will hold the price",
                           "extend_quote", now)
    assert out["next"] == "extend_quote" and out["ticket_status"] != "closed"
    assert w.fresh.status == "closed" and await due_timers(session, rfq_id=w.fresh.id) == []
    statuses = set((await session.scalars(select(RfqVendor.status).where(RfqVendor.rfq_id == w.fresh.id))).all())
    assert "sent" not in statuses
    old = await session.get(Selection, w.old.id, populate_existing=True)
    assert (old.status, old.po_hold_reason) == ("po_on_hold", "quote_expired")
    asked = await mails(session, w.ticket, "quote_extension_request")
    assert len(asked) == 1 and asked[0].to_addresses == [w.old_vendor.quote_email]
    assert "extend the quote" in asked[0].body and "ProcureMate" in asked[0].body
    stopped = await events(session, "p2p.fresh_rfq_stopped", ticket_number=w.ticket.ticket_number)
    assert len(stopped) == 1 and stopped[0]["next"] == "extend_quote"

    # a date in the past is refused; the vendor's new date raises the PO with every check
    error = await refused(FRESH.extend(session, identity, w.agent, w.ticket.ticket_number,
                                       (now - timedelta(days=3)).date(), "phone", now, get_settings()))
    assert error.code == "date_in_past"
    done = await FRESH.extend(session, identity, w.agent, w.ticket.ticket_number,
                              (now + timedelta(days=10)).date(), "Vendor email of today", now, get_settings())
    assert done["action"] == "po_raised" and done["po_number"]
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == w.ticket.id))
    assert po.selection_id == w.old.id
    assert len(await events(session, "p2p.quote_validity_extended", ticket_number=w.ticket.ticket_number)) == 1


@pytest.mark.asyncio
async def test_stop_then_close_the_ticket(session, identity, tmp_path, monkeypatch):
    w = await fresh_world(session, identity, tmp_path, monkeypatch)
    out = await FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, "Not needed any more, call 9876543210",
                           "close", datetime.now(timezone.utc))
    assert out["ticket_status"] == "closed"
    assert await due_timers(session, ticket_id=w.ticket.id) == []
    old = await session.get(Selection, w.old.id, populate_existing=True)
    assert old.status == "closed"
    note = (await notes(session, w.ticket, "customer"))[-1].body
    assert note.startswith(f"Your request {w.ticket.ticket_number} has been closed by the finance team.")
    assert "9876543210" not in note
    event = (await events(session, "p2p.fresh_rfq_stopped", ticket_number=w.ticket.ticket_number))[0]
    assert event["next"] == "close" and "9876543210" not in event["reason"]


@pytest.mark.asyncio
async def test_only_the_assigned_agent_and_only_an_open_fresh_rfq(session, identity, tmp_path, monkeypatch):
    w = await fresh_world(session, identity, tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    error = await refused(FRESH.stop(session, identity, uuid.uuid4(), w.ticket.ticket_number, "x", "close", now))
    assert error.code == "not_assigned_agent"
    error = await refused(FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, " ", "close", now))
    assert error.code == "reason_required"
    error = await refused(FRESH.extend(session, identity, w.agent, w.ticket.ticket_number,
                                       (now + timedelta(days=5)).date(), "x", now, get_settings()))
    assert error.code == "no_extension_asked"                               # stop first
    await FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, "x", "extend_quote", now)
    error = await refused(FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, "x", "close", now))
    assert error.code == "no_fresh_rfq"                                     # already stopped


@pytest.mark.asyncio
async def test_the_panel_state_follows_the_steps(session, identity, tmp_path, monkeypatch):
    w = await fresh_world(session, identity, tmp_path, monkeypatch)
    assert await FRESH.state(session, w.ticket) == {"round": 2, "can_stop": True, "awaiting_extension": False}
    await FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, "x", "extend_quote",
                     datetime.now(timezone.utc))
    assert await FRESH.state(session, w.ticket) == {"round": 2, "can_stop": False, "awaiting_extension": True}


@pytest.mark.asyncio
async def test_a_vendor_reply_after_the_stop_is_refused_cleanly(session, identity, tmp_path, monkeypatch):
    """Owner check (after C1): a reply "RT… / V…" to the stopped fresh RFQ is a clean 4xx, never a 500."""
    import httpx
    from app.api.mail import get_quote_reader
    from app.api.master_data import get_identity
    from app.core.auth import auth
    from app.db import get_session
    from app.main import app
    from tests.test_purchase_api import principal

    w = await fresh_world(session, identity, tmp_path, monkeypatch)
    await FRESH.stop(session, identity, w.agent, w.ticket.ticket_number, "Vendor will hold the price",
                     "extend_quote", datetime.now(timezone.utc))
    asked = (await session.scalars(select(RfqVendor).where(RfqVendor.rfq_id == w.fresh.id))).all()
    vendor = next(v for v in w.vendors if v.id == asked[0].vendor_id)
    reference, sender = f"{w.ticket.ticket_number} / {vendor.vendor_code}", vendor.quote_email
    before = len(await events(session, "p2p.vendor_reply_refused"))

    async def same_session():
        yield session

    async def no_read(*args, **kwargs):
        return None

    app.dependency_overrides.update({get_session: same_session, get_identity: lambda: identity,
                                     get_quote_reader: lambda: no_read,
                                     auth.current_user: lambda: principal(w.agent, "finance_support_agent")})
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await client.post("/mail/simulator/vendor-replies",
                                  data={"reference": reference, "from_address": sender,
                                        "text": "Unit price 70000, GST 18%, delivery 7 days, valid 15 days."})
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 409, r.text                                      # a clean refusal, never a 500
    assert r.json()["code"] == "closed_reference" and "closed" in r.json()["message"]
    assert len(await events(session, "p2p.vendor_reply_refused")) == before + 1
