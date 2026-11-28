"""P2.1: RFQ out (docs/P2P_DESIGN.md section 4 stage 6, sections 6, 7, 12, 13; owner decisions 27 Nov).
Supervisor called directly with the test session and a fake Identity; the worker with a fixed `now`."""
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.models import (EmailMessage, OutboxEvent, Reminder, Requisition, RfqVendor, Setting, Ticket, TicketNote,
                        Vendor, VendorItem)
from app.settings import get_settings
from app.supervisor import approval as A
from app.supervisor import purchase as P
from app.supervisor import rfq as RFQ
from app.supervisor import sourcing as SRC
from app.tickets import views as V
from app.tools import ticket as T
from tests.purchase_data import events, make_agent, make_vendor, make_world, only_these_agents, request_body
from tests.test_sourcing import found, raise_sourcing

HOUR = timedelta(hours=1)


async def only_these_reminders(session) -> None:
    await session.execute(update(Reminder).where(Reminder.status == "due").values(status="cancelled"))


async def item_vendors(session, item) -> list[Vendor]:
    return list((await session.scalars(select(Vendor).join(VendorItem, VendorItem.vendor_id == Vendor.id)
                                       .where(VendorItem.item_id == item.id).order_by(Vendor.vendor_code))).all())


async def give_emails(session, item, contact=True) -> list[Vendor]:
    vendors = await item_vendors(session, item)
    for v in vendors:
        v.quote_email = f"quotes.{v.vendor_code.lower()}@vendor.example"
        v.contact_person = f"Contact {v.vendor_code}" if contact else None
    await session.flush()
    return vendors


async def set_company(session, city: str | None) -> str:
    """One company delivery address; returns the delivery_location text a request with the default gets."""
    address = {"label": "Pune office", "address": "Plot 4, Hinjewadi Phase 1, Pune 411057", "city": city}
    await session.merge(Setting(key="company", value={"legal_name": "Test Co", "delivery_addresses": [address]}))
    await session.flush()
    return f"{address['label']}: {address['address']}"


@pytest_asyncio.fixture
async def world(session, identity):
    await only_these_agents(session)
    await only_these_reminders(session)
    w = await make_world(session, identity)
    w.agent = await make_agent(session, identity)
    return w


async def raise_and_approve(session, identity, w, **body):
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w, **body))
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, w.employee, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, w.employee, rid)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    return ticket, await RFQ.latest_rfq(session, ticket)


async def rows(session, rfq) -> list[RfqVendor]:
    return list((await session.scalars(select(RfqVendor).where(RfqVendor.rfq_id == rfq.id))).all())


async def mails(session, ticket, kind) -> list[EmailMessage]:
    return list((await session.scalars(select(EmailMessage).where(EmailMessage.ticket_id == ticket.id,
                                                                  EmailMessage.kind == kind)
                                       .order_by(EmailMessage.created_at, EmailMessage.subject))).all())


async def notes(session, ticket, note_type) -> list[TicketNote]:
    return list((await session.scalars(select(TicketNote).where(TicketNote.ticket_id == ticket.id,
                                                                TicketNote.note_type == note_type)
                                       .order_by(TicketNote.id))).all())


async def due(session, rfq) -> list[tuple[str, timedelta]]:
    found_ = (await session.scalars(select(Reminder).where(Reminder.rfq_id == rfq.id, Reminder.status == "due")
                                    .order_by(Reminder.due_at))).all()
    return [(r.kind, r.due_at - rfq.sent_at) for r in found_]


async def ticket_events(session, ticket) -> list[dict]:
    rows_ = (await session.scalars(select(OutboxEvent).order_by(OutboxEvent.id))).all()
    return [e.payload for e in rows_ if e.payload.get("ticket_number") == ticket.ticket_number]


# ---------------------------------------------------------------- send
@pytest.mark.asyncio
async def test_approval_sends_one_separate_rfq_per_vendor(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item)
    ticket, rfq = await raise_and_approve(session, identity, w)
    assert ticket.status == "in_progress"
    assert (rfq.round, rfq.status, rfq.vendors_mapped, rfq.vendors_asked, rfq.min_quotes) == (1, "open", 3, 3, 3)
    assert rfq.due_at - rfq.sent_at == timedelta(hours=24)
    saved = await rows(session, rfq)
    assert len(saved) == 3 and {r.status for r in saved} == {"sent"}
    assert all(r.due_at == rfq.due_at and r.message_id for r in saved)

    agent = identity.people[w.agent]
    sent = await mails(session, ticket, "rfq")
    assert len(sent) == 3
    for vendor in vendors:
        mail = next(m for m in sent if m.vendor_id == vendor.id)
        assert mail.to_addresses == [vendor.quote_email] and mail.to_user_ids == []
        assert mail.cc_addresses == [agent["email"]] and mail.cc_user_ids == [w.agent]
        assert f"RFQ {ticket.ticket_number} / {vendor.vendor_code}" in mail.subject
        assert f"Dear Contact {vendor.vendor_code}," in mail.body and w.item.item_code in mail.body
        for field in ("Unit price (excluding GST)", "GST %", "Total amount", "Delivery time", "Quote validity",
                      "Payment terms", "within 24 hours", "Needed by:", "do not send bank details"):
            assert field in mail.body
        for other in vendors:                    # section 12: a vendor never sees another vendor
            if other.id != vendor.id:
                assert other.vendor_code not in mail.body + mail.subject and other.name not in mail.body
        assert "Mumbai office" not in mail.body  # a typed address is never sent (owner decision 27 Nov)
        assert RFQ.NO_CITY in mail.body

    customer = await notes(session, ticket, "customer")
    assert customer[-1].body.endswith("is approved by " + identity.people[w.partner]["full_name"] +
                                      "; we have asked vendors for quotes.")
    assert sum("approved" in n.body for n in customer) == 1        # one customer note for approval + RFQ
    work = (await notes(session, ticket, "work"))[-1].body
    assert "RFQ sent to 3 vendors" in work and "finance agent in CC" in work and "minimum" not in work
    assert await due(session, rfq) == [("rfq_vendor_reminder", 18 * HOUR), ("rfq_agent_check", 24 * HOUR),
                                       ("rfq_finalise_due", 48 * HOUR)]          # P2.3: the 48 h recommendation

    event = (await events(session, "p2p.rfq_sent", ticket_number=ticket.ticket_number))[0]
    assert event["vendor_codes"] == [v.vendor_code for v in vendors] and event["below_minimum"] is False
    assert event["vendors_asked"] == 3 and event["agent_in_cc"] is True
    mailed = await events(session, "p2p.email_sent", ticket_number=ticket.ticket_number, kind="rfq")
    assert sorted(m["vendor_code"] for m in mailed) == [v.vendor_code for v in vendors]
    assert "@" not in str(await ticket_events(session, ticket))      # no email or address in any audit event
    assert "Hinjewadi" not in str(await ticket_events(session, ticket))


@pytest.mark.asyncio
async def test_send_again_returns_the_same_rfq(session, identity, world):
    w = world
    await give_emails(session, w.item)
    ticket, rfq = await raise_and_approve(session, identity, w)
    req = await session.get(Requisition, rfq.requisition_id)
    again = await RFQ.send_rfqs(session, identity, ticket, req)
    assert again.id == rfq.id and len(await mails(session, ticket, "rfq")) == 3
    assert len(await events(session, "p2p.rfq_sent", ticket_number=ticket.ticket_number)) == 1


@pytest.mark.asyncio
async def test_time_scale_shortens_the_rfq_hours(session, identity, world, monkeypatch):
    scaled = get_settings().model_copy(update={"time_scale": 1440})
    monkeypatch.setattr(RFQ, "get_settings", lambda: scaled)
    await give_emails(session, world.item)
    _, rfq = await raise_and_approve(session, identity, world)
    assert rfq.due_at - rfq.sent_at == timedelta(minutes=1)
    assert [d for _, d in await due(session, rfq)] == [timedelta(seconds=45), timedelta(minutes=1),
                                                       timedelta(minutes=2)]


@pytest.mark.asyncio
async def test_two_vendors_is_below_the_minimum_and_alerts_the_agent(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item)
    await session.execute(update(VendorItem).where(VendorItem.vendor_id == vendors[0].id).values(status="inactive"))
    ticket, rfq = await raise_and_approve(session, identity, w)
    assert (rfq.vendors_mapped, rfq.vendors_asked) == (2, 2)
    assert len(await mails(session, ticket, "rfq")) == 2              # RFQ to the vendors we have (Q1)
    work = (await notes(session, ticket, "work"))[-1].body
    assert "Only 2 of the minimum 3 vendors were asked" in work and "add vendors" in work
    alert = await mails(session, ticket, "rfq_agent_alert")
    assert len(alert) == 1 and alert[0].to_user_ids == [w.agent] and "only 2 of 3" in alert[0].subject
    event = (await events(session, "p2p.rfq_sent", ticket_number=ticket.ticket_number))[0]
    assert event["below_minimum"] is True and event["vendors_mapped"] == 2
    assert not await events(session, "p2p.ticket_raised", ticket_type="procurement",
                            requisition_id=str(rfq.requisition_id))   # no PT ticket


@pytest.mark.asyncio
async def test_vendor_without_quote_email_is_not_sent_and_named(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item, contact=False)
    vendors[1].quote_email = None
    ticket, rfq = await raise_and_approve(session, identity, w)
    by_vendor = {r.vendor_id: r for r in await rows(session, rfq)}
    skipped = by_vendor[vendors[1].id]
    assert skipped.status == "not_sent" and skipped.reason == "no_quote_email" and skipped.message_id is None
    assert (rfq.vendors_mapped, rfq.vendors_asked) == (3, 2)
    sent = await mails(session, ticket, "rfq")
    assert len(sent) == 2 and f"Dear {vendors[0].name} team," in sent[0].body + sent[1].body
    work = (await notes(session, ticket, "work"))[-1].body
    assert f"Not sent (no quote email in master data): {vendors[1].vendor_code}" in work
    assert "Only 2 of the minimum 3" in work                         # it counts against the minimum (Q2)
    event = (await events(session, "p2p.rfq_sent", ticket_number=ticket.ticket_number))[0]
    assert event["not_sent_vendor_codes"] == [vendors[1].vendor_code]
    assert len(await mails(session, ticket, "rfq_agent_alert")) == 1


@pytest.mark.asyncio
async def test_inactive_vendor_is_left_out(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item)
    vendors[2].status = "inactive"
    extra = await make_vendor(session, w.item, 70000, mapping_status="inactive")
    extra.quote_email = "x@vendor.example"
    ticket, rfq = await raise_and_approve(session, identity, w)
    assert {r.vendor_id for r in await rows(session, rfq)} == {vendors[0].id, vendors[1].id}


@pytest.mark.asyncio
async def test_no_vendor_left_alerts_the_agent_and_sets_no_timer(session, identity, world):
    w = world
    await give_emails(session, w.item)
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w))
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, w.employee, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, w.employee, rid)
    await session.execute(update(VendorItem).where(VendorItem.item_id == w.item.id).values(status="inactive"))
    await A.decide(session, identity, w.partner, done["ticket_number"], A.APPROVE)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    rfq = await RFQ.latest_rfq(session, ticket)
    assert (rfq.vendors_mapped, rfq.vendors_asked) == (0, 0) and await rows(session, rfq) == []
    assert await due(session, rfq) == []
    assert "No RFQ could be sent" in (await notes(session, ticket, "work"))[-1].body
    assert len(await mails(session, ticket, "rfq_agent_alert")) == 1
    assert "Finance support is arranging vendor quotes" in (await notes(session, ticket, "customer"))[-1].body


@pytest.mark.asyncio
async def test_unassigned_ticket_sends_without_cc(session, identity, world):
    w = world
    await give_emails(session, w.item)
    await only_these_agents(session)                                 # nobody to assign
    ticket, rfq = await raise_and_approve(session, identity, w)
    assert ticket.assigned_agent_id is None
    assert all(m.cc_addresses == [] for m in await mails(session, ticket, "rfq"))
    assert "nobody is in CC" in (await notes(session, ticket, "work"))[-1].body
    assert (await events(session, "p2p.rfq_sent", ticket_number=ticket.ticket_number))[0]["agent_in_cc"] is False


@pytest.mark.asyncio
async def test_company_address_city_is_the_only_location_vendors_see(session, identity, world):
    w = world
    await give_emails(session, w.item)
    location = await set_company(session, "Pune")
    body = request_body(w)
    body.pop("delivery_location")                                    # the default company address is used
    answer, _ = await P.start_request(session, identity, w.employee, body)
    assert answer["delivery_location"] == location
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, w.employee, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, w.employee, rid)
    await A.decide(session, identity, w.partner, done["ticket_number"], A.APPROVE)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    for mail in await mails(session, ticket, "rfq"):
        assert "Delivery city: Pune" in mail.body and "Hinjewadi" not in mail.body


@pytest.mark.asyncio
async def test_company_address_without_city_is_shared_with_the_po(session, identity, world):
    req = Requisition(delivery_location=await set_company(session, None))
    assert await RFQ.delivery_city(session, req) is None
    req.delivery_location = await set_company(session, "  Pune ")
    assert await RFQ.delivery_city(session, req) == "Pune"
    req.delivery_location = "5th floor, somewhere else"
    assert await RFQ.delivery_city(session, req) is None


@pytest.mark.asyncio
async def test_sourcing_rt_gets_an_rfq_to_the_one_vendor_found(session, identity, world):
    """P2.5 (owner decision Q1, option A; replaces the P2.1 rule "sourcing RTs get no RFQ"): Vendor found sends an
    RFQ to that ONE vendor, minimum 1, before any approval."""
    w = world
    w.buyer = identity.add_procurement(f"buyer{uuid.uuid4().hex[:6]}@company.com")
    ticket, s = await raise_sourcing(session, identity, w)
    vendor, _ = await found(session, w, ticket, identity=identity)
    rfq = await RFQ.latest_rfq(session, ticket)
    assert (rfq.purpose, rfq.round, rfq.vendors_asked, rfq.min_quotes) == ("sourcing", 1, 1, 1)
    sent = await mails(session, ticket, "rfq")
    assert len(sent) == 1 and sent[0].vendor_id == vendor.id and "Ergonomic chair" in sent[0].subject
    assert "below_minimum" not in str((await V.ticket_detail(session, ticket))["rfq"]) or \
        (await V.ticket_detail(session, ticket))["rfq"]["below_minimum"] is False
    assert await A.latest_approval(session, ticket) is None


@pytest.mark.asyncio
async def test_self_approval_note_follows_the_same_pattern(session, identity, world):
    w = world
    await give_emails(session, w.item)
    answer, _ = await P.start_request(session, identity, w.partner, request_body(w))
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, w.partner, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, w.partner, rid)
    await A.decide(session, identity, w.partner, done["ticket_number"], A.APPROVE)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    assert (await notes(session, ticket, "customer"))[-1].body.endswith(
        "(self-approval); we have asked vendors for quotes.")


@pytest.mark.asyncio
async def test_ticket_detail_shows_the_rfq_panel(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item)
    vendors[0].quote_email = None
    ticket, rfq = await raise_and_approve(session, identity, w)
    panel = (await V.ticket_detail(session, ticket))["rfq"]
    assert panel["vendors_asked"] == 2 and panel["below_minimum"] is True and panel["received"] == 0
    assert [v["vendor_code"] for v in panel["vendors"]] == [v.vendor_code for v in vendors]
    assert [v["status"] for v in panel["vendors"]] == ["not_sent", "sent", "sent"]
    assert panel["vendors"][0]["reason"] == "no_quote_email" and panel["vendors"][1]["due_at"] == panel["due_at"]
    assert "@" not in str(panel)


# ---------------------------------------------------------------- timers (P2P worker)
@pytest.mark.asyncio
async def test_worker_18h_vendor_reminder_and_24h_agent_check(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item)
    ticket, rfq = await raise_and_approve(session, identity, w)
    assert await A.run_due(session, now=rfq.sent_at + 17 * HOUR, identity=identity) == 0

    assert await A.run_due(session, now=rfq.sent_at + 18 * HOUR, identity=identity) == 1
    reminders = await mails(session, ticket, "rfq_reminder")
    assert len(reminders) == 3 and all("quote due in 6 hours" in m.subject for m in reminders)
    assert {m.vendor_id for m in reminders} == {v.id for v in vendors}
    assert all(m.cc_user_ids == [w.agent] for m in reminders)
    assert (await events(session, "p2p.rfq_vendor_reminder_sent", ticket_number=ticket.ticket_number))[0][
        "vendor_codes"] == [v.vendor_code for v in vendors]

    assert await A.run_due(session, now=rfq.sent_at + 24 * HOUR, identity=identity) == 1
    check = await mails(session, ticket, "rfq_agent_check")
    assert len(check) == 1 and check[0].to_user_ids == [w.agent] and "0 of 3" in check[0].subject
    assert "Can we go ahead with the quotes received?" in check[0].body
    assert "these quotes arrived (0 of 3): none yet" in (await notes(session, ticket, "work"))[-1].body
    assert {r.status for r in await rows(session, rfq)} == {"sent"}         # replies come in P2.2
    event = (await events(session, "p2p.rfq_agent_check_sent", ticket_number=ticket.ticket_number))[0]
    assert (event["received"], event["asked"]) == (0, 3)
    assert await due(session, rfq) == [("rfq_finalise_due", 48 * HOUR)]       # P2.3
    assert await A.run_due(session, now=rfq.sent_at + 25 * HOUR, identity=identity) == 0


@pytest.mark.asyncio
async def test_worker_skips_vendors_that_already_replied(session, identity, world):
    w = world
    vendors = await give_emails(session, w.item)
    ticket, rfq = await raise_and_approve(session, identity, w)
    replied = next(r for r in await rows(session, rfq) if r.vendor_id == vendors[0].id)
    replied.status, replied.replied_at = "replied", rfq.sent_at + HOUR      # what P2.2 will do
    await A.run_due(session, now=rfq.sent_at + 24 * HOUR, identity=identity)
    assert len(await mails(session, ticket, "rfq_reminder")) == 2
    check = (await mails(session, ticket, "rfq_agent_check"))[0]
    assert "1 of 3" in check.subject and f"These quotes arrived (1 of 3): {vendors[0].vendor_code}" in check.body


@pytest.mark.asyncio
async def test_closed_ticket_cancels_the_rfq_timers(session, identity, world):
    w = world
    await give_emails(session, w.item)
    ticket, rfq = await raise_and_approve(session, identity, w)
    await T.set_status(session, ticket, "cancelled", by=str(w.agent), by_type="person", reason="test")
    assert await A.run_due(session, now=rfq.sent_at + 24 * HOUR, identity=identity) == 0
    assert await mails(session, ticket, "rfq_reminder") == [] and await mails(session, ticket, "rfq_agent_check") == []
    cancelled = await events(session, "p2p.reminder_cancelled", ticket_number=ticket.ticket_number)
    assert {e["kind"] for e in cancelled} == {"rfq_vendor_reminder", "rfq_agent_check"}
