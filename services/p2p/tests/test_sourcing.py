"""P1.7: items that are not in the catalogue (owner decisions 25 and 26 Nov). Supervisor called directly with the
test session and a fake Identity; the worker step with a fixed `now`."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.models import (DecisionTrace, EmailMessage, PartnerApproval, Reminder, Requisition, Rfq, Selection,
                        Sourcing, Ticket, TicketNote)
from app.supervisor import approval as A
from app.supervisor import finalise as FIN
from app.supervisor import purchase as P
from app.supervisor import sourcing as SRC
from app.tools import check as CHECK
from app.tools.errors import PurchaseError
from tests.purchase_data import TOMORROW, events, make_agent, make_vendor, make_world, only_these_agents
from tests.quote_data import DECLINED, FakeChat, declined_text, now_plus, reader, reply

SPEC = "Mesh back, adjustable arms, call 9876543210 for colour"


async def only_these_reminders(session) -> None:
    await session.execute(update(Reminder).where(Reminder.status == "due").values(status="cancelled"))


def sourcing_body(**extra) -> dict:
    return {"request_id": f"req-{uuid.uuid4()}", "item_name": "Ergonomic chair", "specification": SPEC,
            "quantity": "3", "need_by": TOMORROW, "delivery_location": "Mumbai office", **extra}


@pytest_asyncio.fixture
async def world(session, identity):
    await only_these_agents(session)
    await only_these_reminders(session)
    w = await make_world(session, identity)
    w.agent = await make_agent(session, identity)
    w.buyer = identity.add_procurement(f"buyer{uuid.uuid4().hex[:6]}@company.com")
    return w


async def raise_sourcing(session, identity, w, requester=None) -> tuple[Ticket, Sourcing]:
    requester = requester or w.employee
    answer, created = await SRC.start_sourcing(session, identity, requester, sourcing_body())
    assert created
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, requester, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, requester, rid)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id))
    return ticket, s


async def notes(session, ticket, note_type=None) -> list[TicketNote]:
    query = select(TicketNote).where(TicketNote.ticket_id == ticket.id).order_by(TicketNote.id)
    if note_type:
        query = query.where(TicketNote.note_type == note_type)
    return list((await session.scalars(query)).all())


async def mails(session, ticket, kind) -> list[EmailMessage]:
    return list((await session.scalars(select(EmailMessage).where(EmailMessage.ticket_id == ticket.id,
                                                                  EmailMessage.kind == kind)
                                       .order_by(EmailMessage.created_at))).all())


async def due(session, s) -> list[tuple[str, int]]:
    rows = (await session.scalars(select(Reminder).where(Reminder.sourcing_id == s.id, Reminder.status == "due")
                                  .order_by(Reminder.due_at))).all()
    return [(r.kind, r.seq) for r in rows]


async def refused(call) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await call
    return error.value


async def found(session, w, ticket, *, price="4500", lead=10, identity=None, **extra):
    """Procurement's Vendor found. P2.5 (option A): the vendor needs a quote email; it is asked for a quote."""
    vendor = await make_vendor(session, w.item, 1000)
    vendor.quote_email = f"quotes.{vendor.vendor_code.lower()}@vendor.example"
    await session.flush()
    return vendor, await SRC.vendor_found(session, w.buyer, ticket.ticket_number,
                                          {"vendor_code": vendor.vendor_code, "unit_price": price,
                                           "lead_time_days": lead, **extra}, identity=identity)


def vendor_quote(unit: int, *, gst: int = 18, delivery: int = 10, qty: int = 3) -> tuple[str, dict]:
    total = CHECK._money(Decimal(unit) * qty * (1 + Decimal(gst) / 100))
    text = (f"Unit price Rs. {unit}, GST {gst}%, total Rs. {CHECK.plain(total)}, delivery {delivery} days, "
            "valid 30 days, payment 30 days after invoice")
    return text, {"declined": False, "unit_price": unit, "gst_percent": gst, "total": str(total),
                  "delivery_days": delivery, "validity_days": 30, "payment_terms": "30 days after invoice",
                  "currency": "INR"}


async def quoted(session, identity, w, ticket, *, unit=4500, gst=18, delivery=10, price="4500"):
    """Option A steps 1-4: Vendor found -> the vendor quotes -> the assigned agent finalises -> the requester is
    asked to confirm the quoted cost."""
    vendor, _ = await found(session, w, ticket, price=price, identity=identity)
    text, facts = vendor_quote(unit, gst=gst, delivery=delivery)
    result = await reply(session, w, ticket, vendor, text)
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    done = await FIN.finalise(session, identity, w.agent, ticket.ticket_number, uuid.UUID(result["quote_id"]), None)
    assert done["action"] == "awaiting_approval", done
    return vendor


# ---------------------------------------------------------------- raise
@pytest.mark.asyncio
async def test_draft_has_no_estimate_and_the_ticket_goes_to_procurement(session, identity, world):
    w = world
    answer, _ = await SRC.start_sourcing(session, identity, w.employee, sourcing_body())
    assert answer["source"] == "non_catalogue" and answer["estimate"] is None and answer["no_vendor"]
    assert answer["item"]["name"] == "Ergonomic chair" and answer["item"]["item_code"] is None
    assert "noted for procurement" in answer["text"] and "no delivery date can be promised" in answer["text"]
    assert "₹" not in answer["text"] and "Usual delivery" not in answer["text"]
    rid = uuid.UUID(answer["requisition_id"])
    checked = await P.check_request_codes(session, identity, w.employee, rid,
                                          {"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert checked["budget_ok"] is None and "send the request to procurement" in checked["text"]

    done = await P.confirm(session, identity, w.employee, rid)
    assert done["ticket_status"] == "awaiting_procurement" and done["procurement_ticket_number"] is None
    assert "Procurement checks whether the item can be sourced" in done["text"]
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    assert ticket.ticket_number.startswith("RT") and ticket.assigned_agent_id == w.agent
    assert len((await session.scalars(select(Ticket).where(Ticket.requisition_id == rid))).all()) == 1   # no PT
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id))
    assert s.status == "open" and await due(session, s) == [("sourcing_check", 1)]
    customer = await notes(session, ticket, "customer")
    assert "Procurement checks whether this item can be sourced" in customer[-1].body

    request = await mails(session, ticket, "sourcing_request")
    assert len(request) == 1 and request[0].to_user_ids == [w.buyer]
    assert ticket.ticket_number in request[0].subject and SPEC in request[0].body

    asked = (await events(session, "p2p.sourcing_requested", requisition_id=str(rid)))[0]
    assert asked["item_name"] == "Ergonomic chair" and asked["specification_chars"] == len(SPEC)
    submitted = (await events(session, "p2p.request_submitted", requisition_id=str(rid)))[0]
    assert submitted["source"] == "non_catalogue" and submitted["item_code"] is None
    assert "@" not in str(asked) + str(submitted) and "Mumbai" not in str(submitted)
    assert await A.latest_approval(session, ticket) is None          # no partner approval before the cost


@pytest.mark.asyncio
async def test_same_request_id_returns_the_same_draft(session, identity, world):
    body = sourcing_body()
    first, created = await SRC.start_sourcing(session, identity, world.employee, body)
    again, created_again = await SRC.start_sourcing(session, identity, world.employee, body)
    assert created and not created_again and again["requisition_id"] == first["requisition_id"]


@pytest.mark.asyncio
async def test_item_name_is_required(session, identity, world):
    error = await refused(SRC.start_sourcing(session, identity, world.employee, sourcing_body(item_name="  ")))
    assert error.status == 422 and error.code == "invalid_fields"


# ---------------------------------------------------------------- worker: reminders and the finance agent
@pytest.mark.asyncio
async def test_daily_reminders_then_the_finance_agent_after_3_quiet_days(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    t0 = s.created_at
    for day in (1, 2, 3, 4):
        assert await A.run_due(session, now=t0 + timedelta(days=day, seconds=1), identity=identity) == 1
    assert len(await mails(session, ticket, "sourcing_reminder")) == 4
    alert = await mails(session, ticket, "sourcing_agent_alert")
    assert len(alert) == 1 and alert[0].to_user_ids == [w.agent]                 # once, on day 3
    work = [n.body for n in await notes(session, ticket, "work")]
    assert sum("has not given an update in 3 days" in b for b in work) == 1
    assert [e["days"] for e in await events(session, "p2p.sourcing_agent_alerted",
                                            ticket_number=ticket.ticket_number)] == [3]


@pytest.mark.asyncio
async def test_a_procurement_update_skips_the_next_reminder(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    t0 = s.created_at
    assert await SRC.procurement_noted(session, ticket, now=t0 + timedelta(hours=5))
    await A.run_due(session, now=t0 + timedelta(days=1, seconds=1), identity=identity)
    assert await mails(session, ticket, "sourcing_reminder") == []              # an update came: no reminder
    await A.run_due(session, now=t0 + timedelta(days=2, seconds=2), identity=identity)
    assert len(await mails(session, ticket, "sourcing_reminder")) == 1          # nothing since the last check


@pytest.mark.asyncio
async def test_wait_until_pauses_reminders_then_the_promised_date_passed(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    t0 = s.created_at
    answer = await SRC.wait(session, w.buyer, ticket.ticket_number, {"days": 7, "note": "vendor on leave"}, now=t0)
    assert answer["action"] == "wait_set" and s.wait_until == t0 + timedelta(days=7)
    assert "expects to share the details" in (await notes(session, ticket, "customer"))[-1].body
    assert await A.run_due(session, now=t0 + timedelta(days=3, seconds=1), identity=identity) == 0
    assert await mails(session, ticket, "sourcing_reminder") == []
    assert await A.run_due(session, now=t0 + timedelta(days=7, seconds=1), identity=identity) == 1
    reminder = await mails(session, ticket, "sourcing_reminder")
    assert len(reminder) == 1 and "promised date" in reminder[0].body
    assert await mails(session, ticket, "sourcing_agent_alert") == []           # 3 quiet days count from the date
    error = await refused(SRC.wait(session, w.buyer, ticket.ticket_number, {}))
    assert error.status == 422


@pytest.mark.asyncio
async def test_wait_until_a_date(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    later = (date.today() + timedelta(days=10)).isoformat()
    await SRC.wait(session, w.buyer, ticket.ticket_number, {"until": later})
    assert s.wait_until.date().isoformat() == later
    error = await refused(SRC.wait(session, w.buyer, ticket.ticket_number, {"until": date.today().isoformat()}))
    assert error.code == "invalid_fields"


# ---------------------------------------------------------------- not available
@pytest.mark.asyncio
async def test_not_available_closes_with_the_reason(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    assert (await refused(SRC.not_available(session, w.buyer, ticket.ticket_number, " "))).code == "reason_required"
    answer = await SRC.not_available(session, w.buyer, ticket.ticket_number, "Discontinued; ask 9876543210")
    assert answer["status"] == "closed" and s.status == "not_available"
    assert "Reason: Discontinued; ask 9876543210. The ticket is closed." in (await notes(session, ticket,
                                                                                          "customer"))[-1].body
    assert await due(session, s) == []
    event = (await events(session, "p2p.sourcing_not_available", ticket_number=ticket.ticket_number))[0]
    assert "9876543210" not in event["reason"]
    error = await refused(SRC.wait(session, w.buyer, ticket.ticket_number, {"days": 2}))
    assert error.code == "sourcing_not_open"


# ---------------------------------------------------------------- vendor found -> requester confirms -> approval
@pytest.mark.asyncio
async def test_vendor_found_shows_the_cost_and_waits_for_the_requester(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    inactive = await make_vendor(session, w.item, 1000, vendor_status="inactive")
    error = await refused(SRC.vendor_found(session, w.buyer, ticket.ticket_number,
                                           {"vendor_code": inactive.vendor_code, "unit_price": "10",
                                            "lead_time_days": 3}))
    assert error.code == "vendor_not_active"
    no_email = await make_vendor(session, w.item, 1000)                   # P2.5: it must be asked for a quote
    error = await refused(SRC.vendor_found(session, w.buyer, ticket.ticket_number,
                                           {"vendor_code": no_email.vendor_code, "unit_price": "10",
                                            "lead_time_days": 3}, identity=identity))
    assert error.code == "vendor_no_quote_email"

    # step 1-2: Vendor found -> an RFQ to that ONE vendor; the requester is told, nothing to confirm yet
    vendor, answer = await found(session, w, ticket, price="4500.50", lead=10, item_code=w.item.item_code,
                                 identity=identity)
    assert answer["status"] == "awaiting_procurement" and s.status == "quote_requested"
    assert s.item_id == w.item.id and s.vendor_id == vendor.id
    rfq_mail = await mails(session, ticket, "rfq")
    assert len(rfq_mail) == 1 and rfq_mail[0].to_addresses == [vendor.quote_email]
    assert "Ergonomic chair" in rfq_mail[0].body and f"{ticket.ticket_number} / {vendor.vendor_code}" in \
        rfq_mail[0].subject
    assert answer["rfq"]["vendors_asked"] == 1 and answer["rfq"]["min_quotes"] == 1
    assert not await mails(session, ticket, "rfq_agent_alert")             # no "fewer than 3" alert
    note = (await notes(session, ticket, "customer"))[-1].body
    assert "asked them for a formal quote" in note and "₹" not in note
    assert await due(session, s) == []                                    # no confirm timers yet
    trace = await session.get(DecisionTrace, s.trace_id)
    assert trace.kind == "sourcing_result" and trace.resolution["vendor_code"] == vendor.vendor_code

    # step 3-4: the vendor quotes (GST, payment terms, validity), the agent finalises -> the requester confirms
    text, facts = vendor_quote(4600, gst=18, delivery=12)
    result = await reply(session, w, ticket, vendor, text)
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    done = await FIN.finalise(session, identity, w.agent, ticket.ticket_number, uuid.UUID(result["quote_id"]), None)
    assert done["action"] == "awaiting_approval" and done["ticket_status"] == "awaiting_requester_confirmation"
    await session.refresh(s)
    assert s.status == "vendor_found" and s.total == Decimal("13800.00") and s.lead_time_days == 12
    note = (await notes(session, ticket, "customer"))[-1].body
    assert "₹13,800 excluding GST" in note and "₹16,284 including ₹2,484 GST" in note and "12 days" in note
    assert "closes on day 3" in note and vendor.name not in note
    assert await due(session, s) == [("confirm_reminder", 1), ("confirm_reminder", 2), ("confirm_expiry", 1)]
    assert await A.latest_approval(session, ticket) is None


@pytest.mark.asyncio
async def test_requester_confirms_then_the_partner_approves_the_final_quote(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await quoted(session, identity, w, ticket, unit=4500)
    answer = await SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number)
    assert answer["action"] == "confirmed" and answer["status"] == "awaiting_partner_approval"
    approval = await A.latest_approval(session, ticket)
    assert approval.amount == Decimal("13500.00") and approval.amount_basis == "final_quote"   # the QUOTED cost
    mail = (await mails(session, ticket, "approval_request"))[0]
    assert "Final quoted cost: ₹13,500" in mail.body and "Ergonomic chair (not in the catalogue)" in mail.body
    assert all(r.kind.startswith("approval") or r.kind == "quote_validity" for r in (await session.scalars(
        select(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.status == "due"))).all())
    again = await SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number)
    assert again["action"] == "unchanged"
    decided = await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert decided["ticket_status"] == "in_progress" and decided["item_name"] == "Ergonomic chair"


@pytest.mark.asyncio
async def test_budget_short_at_confirmation_keeps_the_ticket_waiting(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await quoted(session, identity, w, ticket, unit=900000)    # 3 x 9 lakh > the 10 lakh budget
    error = await refused(SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number))
    assert error.status == 409 and error.code == "budget_short" and error.keep
    assert ticket.status == "awaiting_requester_confirmation" and s.status == "vendor_found"
    assert "does not have enough budget" in (await notes(session, ticket, "customer"))[-1].body
    held = (await events(session, "p2p.request_on_hold_budget", ticket_number=ticket.ticket_number))[0]
    assert held["amount_basis"] == "final_quote"


@pytest.mark.asyncio
async def test_cost_not_confirmed_in_3_days_closes(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await quoted(session, identity, w, ticket)
    await session.refresh(s)
    t = s.confirm_expires_at - timedelta(days=3)                 # the 3 days start when the quote is finalised
    await session.execute(update(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.kind.like("rfq%"),
                                                 Reminder.status == "due").values(status="cancelled"))
    assert await A.run_due(session, now=t + timedelta(days=1, seconds=1), identity=identity) == 1
    assert "please confirm it" in (await notes(session, ticket, "customer"))[-1].body.lower()
    assert await A.run_due(session, now=t + timedelta(days=3, seconds=1), identity=identity) == 2   # day 2 + expiry
    await session.refresh(ticket)
    assert ticket.status == "closed" and s.status == "expired"
    assert "cost was not confirmed within 3 days" in (await notes(session, ticket, "customer"))[-1].body
    assert await events(session, "p2p.sourcing_cost_expired", ticket_number=ticket.ticket_number)


# ---------------------------------------------------------------- cancel
@pytest.mark.asyncio
async def test_cancel_while_awaiting_procurement_tells_procurement(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    answer = await SRC.cancel(session, identity, w.employee, ticket.ticket_number)
    assert answer["action"] == "cancelled" and ticket.status == "cancelled" and s.status == "cancelled"
    assert await due(session, s) == []
    told = await mails(session, ticket, "sourcing_cancelled")
    assert len(told) == 1 and told[0].to_user_ids == [w.buyer]
    assert "requester cancelled" in (await notes(session, ticket, "work"))[-1].body
    assert (await SRC.cancel(session, identity, w.employee, ticket.ticket_number))["action"] == "unchanged"
    event = (await events(session, "p2p.request_cancelled", ticket_number=ticket.ticket_number))[0]
    assert event["status_before"] == "awaiting_procurement"


@pytest.mark.asyncio
async def test_cancel_after_vendor_found_but_not_after_confirmation(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await quoted(session, identity, w, ticket)
    assert (await SRC.cancel(session, identity, w.employee, ticket.ticket_number))["action"] == "cancelled"
    assert await due(session, s) == []
    sel = await session.scalar(select(Selection).where(Selection.ticket_id == ticket.id)
                               .execution_options(populate_existing=True))
    assert sel.status == "closed"                                         # P2.5: the waiting selection closes

    other, s2 = await raise_sourcing(session, identity, w)
    await quoted(session, identity, w, other)
    await SRC.confirm_cost(session, identity, w.employee, other.ticket_number)
    error = await refused(SRC.cancel(session, identity, w.employee, other.ticket_number))
    assert error.code == "cannot_cancel"


@pytest.mark.asyncio
async def test_only_the_requester_confirms_or_cancels(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    stranger = identity.add_employee("stranger@company.com", reporting_partner=w.partner)
    for call in (SRC.cancel(session, identity, stranger, ticket.ticket_number),
                 SRC.confirm_cost(session, identity, stranger, ticket.ticket_number)):
        assert (await refused(call)).status == 404
    assert (await refused(SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number))).code == \
        "nothing_to_confirm"


@pytest.mark.asyncio
async def test_procurement_recipients_come_from_identity(session, identity, world):
    people = await SRC.procurement_recipients(session, identity)
    assert {"user_id": str(world.buyer), "email": identity.people[world.buyer]["email"]} in people


def test_reasons_end_with_a_full_stop():
    assert A.sentence("Budget is for Q4") == "Budget is for Q4."
    assert A.sentence("Why now?") == "Why now?" and A.sentence("Done. ") == "Done."


# ---------------------------------------------------------------- P2.5: option A, back to procurement, old flow
@pytest.mark.asyncio
async def test_vendor_declines_so_the_ticket_goes_back_to_procurement(session, identity, world):
    """Owner decision Q14 + addition: procurement is told WHICH vendor declined, and works the ticket again."""
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    vendor, _ = await found(session, w, ticket, identity=identity)
    await reply(session, w, ticket, vendor, declined_text(f"{ticket.ticket_number} / {vendor.vendor_code}"))
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(DECLINED)))
    await session.refresh(s)
    await session.refresh(ticket)
    assert s.status == "open" and ticket.status == "awaiting_procurement"
    rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id).execution_options(populate_existing=True))
    assert rfq.status == "closed" and rfq.purpose == "sourcing"
    work = (await notes(session, ticket, "work"))[-1].body
    assert f"{vendor.vendor_code} ({vendor.name}) declined to quote" in work and "Vendor found again" in work
    told = await mails(session, ticket, "sourcing_back_to_procurement")
    assert len(told) == 1 and told[0].to_user_ids == [w.buyer] and vendor.vendor_code in told[0].body
    customer = (await notes(session, ticket, "customer"))[-1].body
    assert "looking for another vendor" in customer and vendor.name not in customer
    assert await due(session, s) == [("sourcing_check", 2)]                  # daily reminders start again
    event = (await events(session, "p2p.sourcing_back_to_procurement", ticket_number=ticket.ticket_number))[0]
    assert event["declined_vendor_codes"] == [vendor.vendor_code]
    # procurement finds another vendor: a new RFQ round to that one
    other, answer = await found(session, w, ticket, identity=identity)
    assert answer["rfq"]["round"] == 2 and s.status == "quote_requested"


@pytest.mark.asyncio
async def test_vendor_never_quotes_so_after_48_hours_back_to_procurement(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    vendor, _ = await found(session, w, ticket, identity=identity)
    rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id))
    await A.run_due(session, now=rfq.sent_at + timedelta(hours=48, seconds=1), identity=identity)
    await session.refresh(s)
    assert s.status == "open"
    assert f"{vendor.vendor_code} ({vendor.name}) did not send a quote" in (await notes(session, ticket, "work"))[-1].body


@pytest.mark.asyncio
async def test_full_option_a_flow_ends_with_the_purchase_order(session, identity, world, tmp_path, monkeypatch):
    from app.filestore.object_store import LocalFolderStore
    from app.models import PurchaseOrder
    from app.supervisor import purchase_order as PO
    from tests.po_data import set_default_terms, set_po_company
    monkeypatch.setattr(PO, "get_store", lambda: LocalFolderStore(tmp_path))
    await set_po_company(session, po_number_format=f"S{uuid.uuid4().hex[:5].upper()}/{{FY}}/{{SEQ:5}}")
    await set_default_terms(session)
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await quoted(session, identity, w, ticket, unit=4500)
    await SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number)
    await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id))
    assert po is not None and po.amount_excl_gst == Decimal("13500.00") and po.total_incl_gst == Decimal("15930.00")
    assert po.payment_terms == "30 days after invoice" and po.delivery_days == 10
    sel = await session.scalar(select(Selection).where(Selection.ticket_id == ticket.id)
                               .execution_options(populate_existing=True))
    assert sel.status == "po_raised"
    approvals = (await session.scalars(select(PartnerApproval).where(PartnerApproval.ticket_id == ticket.id))).all()
    assert len(approvals) == 1                                               # no round 2: the real price was approved
    customer = (await notes(session, ticket, "customer"))[-1].body
    assert " is approved by " in customer and customer.endswith("The purchase order has been raised; please wait "
                                                                "for delivery.")


@pytest.mark.asyncio
async def test_old_flow_ticket_approved_before_p2_5_asks_the_vendor_for_a_quote(session, identity, world):
    """A sourcing ticket approved on procurement's price before P2.5 (sourcing confirmed, no RFQ): on approval now,
    or with the agent's Request the vendor's quote, the vendor is asked for a formal quote."""
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    vendor = await make_vendor(session, w.item, 1000)
    vendor.quote_email = f"q.{vendor.vendor_code.lower()}@vendor.example"
    # the old flow, written directly: vendor found, cost confirmed, approval sent
    s.status, s.vendor_id, s.unit_price, s.total, s.lead_time_days = "confirmed", vendor.id, Decimal("4500"), \
        Decimal("13500"), 10
    req = await session.get(Requisition, s.requisition_id)
    req.partner_id = w.project.partner_user_id
    await session.flush()
    await A.send_approval(session, identity, ticket, req, amount=Decimal("13500"), amount_basis="final_quote")
    decided = await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert decided["ticket_status"] == "in_progress"
    rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id))
    assert rfq is not None and rfq.purpose == "sourcing" and rfq.vendors_asked == 1
    assert (await notes(session, ticket, "customer"))[-1].body.endswith(
        "We have asked the vendor for a formal quote; you will get an update.")


# ---------------------------------------------------------------- P2.5a (f): no old price after back to procurement
async def views_of(session, w, ticket) -> tuple[dict, dict]:
    from app.tickets import views as V
    staff = (await V.ticket_detail(session, ticket))["sourcing"]
    mine = next(t for t in await V.my_tickets(session, w.employee) if t["ticket_number"] == ticket.ticket_number)
    return staff, mine["sourcing"]


@pytest.mark.asyncio
async def test_after_a_decline_no_old_price_and_staff_see_the_previous_vendor(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    vendor, _ = await found(session, w, ticket, price="2000", identity=identity)
    staff, _ = await views_of(session, w, ticket)
    assert staff["vendor_code"] == vendor.vendor_code and staff["returned"] is False   # current while asked
    await reply(session, w, ticket, vendor, declined_text(f"{ticket.ticket_number} / {vendor.vendor_code}"))
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(DECLINED)))
    await session.refresh(s)
    assert s.status == "open" and s.vendor_id == vendor.id                   # the row keeps the history
    staff, requester = await views_of(session, w, ticket)
    assert staff["returned"] is True and "vendor_code" not in staff
    assert (staff["previous_vendor_code"], staff["previous_vendor_name"], staff["previous_outcome"]) == \
        (vendor.vendor_code, vendor.name, "declined")
    for view in (staff, requester):
        assert (view["unit_price"], view["total"], view["lead_time_days"]) == (None, None, None)
    assert "previous_vendor_code" not in requester and "vendor_code" not in requester   # the requester: no vendor


@pytest.mark.asyncio
async def test_after_no_quote_the_previous_vendor_sent_no_quote(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    vendor, _ = await found(session, w, ticket, price="2000", identity=identity)
    rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id))
    await A.run_due(session, now=rfq.sent_at + timedelta(hours=48, seconds=1), identity=identity)
    staff, requester = await views_of(session, w, ticket)
    assert staff["previous_vendor_code"] == vendor.vendor_code and staff["previous_outcome"] == "no_quote"
    assert staff["total"] is None and requester["total"] is None


@pytest.mark.asyncio
async def test_a_new_sourcing_ticket_has_no_previous_vendor_and_no_price(session, identity, world):
    """Owner addition (28 Nov): a ticket that never had a vendor shows neither, for staff and the requester."""
    w = world
    ticket, _ = await raise_sourcing(session, identity, w)
    staff, requester = await views_of(session, w, ticket)
    for view in (staff, requester):
        assert view["status"] == "open" and view["returned"] is False and view["total"] is None
        assert "previous_vendor_code" not in view and "vendor_code" not in view
