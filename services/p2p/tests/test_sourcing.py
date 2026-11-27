"""P1.7: items that are not in the catalogue (owner decisions 25 and 26 Nov). Supervisor called directly with the
test session and a fake Identity; the worker step with a fixed `now`."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.models import (DecisionTrace, EmailMessage, PartnerApproval, Reminder, Requisition, Sourcing, Ticket,
                        TicketNote)
from app.supervisor import approval as A
from app.supervisor import purchase as P
from app.supervisor import sourcing as SRC
from app.tools.errors import PurchaseError
from tests.purchase_data import TOMORROW, events, make_agent, make_vendor, make_world, only_these_agents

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


async def found(session, w, ticket, *, price="4500", lead=10, **extra):
    vendor = await make_vendor(session, w.item, 1000)
    return vendor, await SRC.vendor_found(session, w.buyer, ticket.ticket_number,
                                          {"vendor_code": vendor.vendor_code, "unit_price": price,
                                           "lead_time_days": lead, **extra})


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
    vendor, answer = await found(session, w, ticket, price="4500.50", lead=10, item_code=w.item.item_code)
    assert answer["status"] == "awaiting_requester_confirmation"
    assert s.total == Decimal("13501.50") and s.item_id == w.item.id and s.vendor_id == vendor.id
    assert answer["sourcing"]["vendor_code"] == vendor.vendor_code
    note = (await notes(session, ticket, "customer"))[-1].body
    assert "₹13,501.50" in note and "GST extra" in note and "10 days" in note and "closes on day 3" in note
    assert await due(session, s) == [("confirm_reminder", 1), ("confirm_reminder", 2), ("confirm_expiry", 1)]
    assert s.confirm_expires_at - s.found_at == timedelta(days=3)
    trace = await session.get(DecisionTrace, s.trace_id)
    assert trace.kind == "sourcing_result" and trace.resolution["vendor_code"] == vendor.vendor_code
    assert await A.latest_approval(session, ticket) is None


@pytest.mark.asyncio
async def test_requester_confirms_then_the_partner_approves_the_final_quote(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await found(session, w, ticket)
    answer = await SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number)
    assert answer["action"] == "confirmed" and answer["status"] == "awaiting_partner_approval"
    approval = await A.latest_approval(session, ticket)
    assert approval.amount == Decimal("13500.00") and approval.amount_basis == "final_quote"
    mail = (await mails(session, ticket, "approval_request"))[0]
    assert "Final quoted cost: ₹13,500" in mail.body and "Ergonomic chair (not in the catalogue)" in mail.body
    assert all(kind.startswith("approval") for kind, _ in [(r.kind, 0) for r in (await session.scalars(
        select(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.status == "due"))).all()])
    again = await SRC.confirm_cost(session, identity, w.employee, ticket.ticket_number)
    assert again["action"] == "unchanged"
    decided = await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert decided["ticket_status"] == "in_progress" and decided["item_name"] == "Ergonomic chair"


@pytest.mark.asyncio
async def test_budget_short_at_confirmation_keeps_the_ticket_waiting(session, identity, world):
    w = world
    ticket, s = await raise_sourcing(session, identity, w)
    await found(session, w, ticket, price="900000")            # 3 x 9 lakh > the 10 lakh budget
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
    await found(session, w, ticket)
    t = s.found_at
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
    await found(session, w, ticket)
    assert (await SRC.cancel(session, identity, w.employee, ticket.ticket_number))["action"] == "cancelled"
    assert await due(session, s) == []

    other, s2 = await raise_sourcing(session, identity, w)
    await found(session, w, other)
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
