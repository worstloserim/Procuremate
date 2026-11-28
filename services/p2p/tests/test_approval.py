"""Stage 5, partner approval (P1.6): send, approve, self-approve, reject, exception route, timers (worker)."""
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.clients.identity import IdentityUnavailable
from app.masterdata.fields import mask_text
from app.models import (DecisionTrace, EmailMessage, PartnerApproval, Project, Reminder, Requisition, Ticket,
                        TicketNote)
from app.settings import get_settings
from app.supervisor import approval as A
from app.supervisor import purchase as P
from app.tools import ticket as T
from app.tools.errors import PurchaseError
from tests.purchase_data import events, make_agent, make_item, make_world, only_these_agents, request_body


async def only_these_reminders(session) -> None:
    """Due reminders already in the dev database are marked cancelled (rolled back after the test), so the
    worker in these tests sees only the reminders the test creates."""
    await session.execute(update(Reminder).where(Reminder.status == "due").values(status="cancelled"))


async def raise_ticket(session, identity, w, requester=None) -> tuple[Ticket, PartnerApproval]:
    requester = requester or w.employee
    answer, _ = await P.start_request(session, identity, requester, request_body(w))
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, requester, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, requester, rid)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    approval = await session.scalar(select(PartnerApproval).where(PartnerApproval.ticket_id == ticket.id))
    return ticket, approval


async def notes(session, ticket, note_type=None) -> list[TicketNote]:
    query = select(TicketNote).where(TicketNote.ticket_id == ticket.id).order_by(TicketNote.id)
    if note_type:
        query = query.where(TicketNote.note_type == note_type)
    return list((await session.scalars(query)).all())


async def reminders(session, approval) -> list[Reminder]:
    return list((await session.scalars(select(Reminder).where(Reminder.approval_id == approval.id)
                                       .order_by(Reminder.due_at))).all())


async def refused(call) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await call
    return error.value


@pytest_asyncio.fixture
async def world(session, identity):
    await only_these_agents(session)
    await only_these_reminders(session)
    await make_agent(session, identity)
    return await make_world(session, identity)


# ---------------------------------------------------------------- send
@pytest.mark.asyncio
async def test_confirm_sends_one_email_with_timers(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    assert ticket.status == "awaiting_partner_approval"
    assert approval.status == "pending" and approval.partner_id == w.partner and not approval.self_approval
    assert str(approval.amount) == "160000.00" and approval.amount_basis == "estimate"
    assert approval.expires_at - approval.sent_at == timedelta(days=3)

    mails = (await session.scalars(select(EmailMessage).where(EmailMessage.ticket_id == ticket.id))).all()
    assert len(mails) == 1                                   # one email only (section 4 stage 5)
    mail = mails[0]
    partner, employee = identity.people[w.partner], identity.people[w.employee]
    manager = identity.people[w.manager]
    assert mail.to_addresses == [partner["email"]] and mail.cc_addresses == [manager["email"]]
    assert mail.to_user_ids == [w.partner] and mail.cc_user_ids == [w.manager]
    assert ticket.ticket_number in mail.subject and mail.kind == "approval_request"
    for part in (employee["full_name"], w.project.project_code, w.task.task_code, "₹1,60,000", "Approvals tab",
                 w.item.item_code):
        assert part in mail.body

    due = await reminders(session, approval)
    assert [(r.kind, r.seq, r.due_at - approval.sent_at) for r in due] == [
        ("approval_reminder", 1, timedelta(days=1)), ("approval_reminder", 2, timedelta(days=2)),
        ("approval_expiry", 3, timedelta(days=3))]

    sent = (await events(session, "p2p.approval_sent", ticket_number=ticket.ticket_number))[0]
    assert sent["partner_id"] == str(w.partner) and sent["message_id"] == mail.message_id
    mailed = (await events(session, "p2p.email_sent", ticket_number=ticket.ticket_number))[0]
    assert mailed["to_user_ids"] == [str(w.partner)] and mailed["cc_user_ids"] == [str(w.manager)]
    assert "@" not in str(sent) + str(mailed)                # no address in audit events


@pytest.mark.asyncio
async def test_send_approval_again_returns_the_same_one(session, identity, world):
    ticket, approval = await raise_ticket(session, identity, world)
    req = await session.get(Requisition, approval.requisition_id)
    again = await A.send_approval(session, identity, ticket, req)
    assert again.id == approval.id
    assert len((await session.scalars(select(EmailMessage).where(EmailMessage.ticket_id == ticket.id))).all()) == 1


@pytest.mark.asyncio
async def test_time_scale_shortens_the_wait(session, identity, world, monkeypatch):
    scaled = get_settings().model_copy(update={"time_scale": 1440})
    monkeypatch.setattr(A, "get_settings", lambda: scaled)
    _, approval = await raise_ticket(session, identity, world)
    assert approval.expires_at - approval.sent_at == timedelta(minutes=3)
    assert [r.due_at - approval.sent_at for r in await reminders(session, approval)] == [
        timedelta(minutes=1), timedelta(minutes=2), timedelta(minutes=3)]


@pytest.mark.asyncio
async def test_no_vendor_ticket_gets_no_approval_yet(session, identity, world):
    w = world
    item = await make_item(session)
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w, item_code=item.item_code))
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, w.employee, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    done = await P.confirm(session, identity, w.employee, rid)
    assert done["ticket_status"] == "awaiting_vendor_details"
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == done["ticket_number"]))
    assert await A.latest_approval(session, ticket) is None


# ---------------------------------------------------------------- approve, self-approve, reject
@pytest.mark.asyncio
async def test_partner_approves(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    answer = await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert answer["action"] == "approved" and answer["ticket_status"] == "in_progress"
    assert approval.status == "approved" and approval.channel == "approvals_tab" and approval.decided_at
    assert all(r.status == "cancelled" for r in await reminders(session, approval))
    trace = await session.get(DecisionTrace, approval.trace_id)
    assert trace.kind == "partner_decision" and trace.decided_by == str(w.partner)
    assert trace.resolution["decision"] == "approved"
    customer = await notes(session, ticket, "customer")
    assert "is approved by" in customer[-1].body and customer[-1].email_status == "queued"
    event = (await events(session, "p2p.approval_approved", ticket_number=ticket.ticket_number))[0]
    assert event["self_approval"] is False and event["channel"] == "approvals_tab"
    assert not await events(session, "p2p.approval_self_approved", ticket_number=ticket.ticket_number)

    again = await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)   # rule 12
    assert again["action"] == "unchanged"
    error = await refused(A.decide(session, identity, w.partner, ticket.ticket_number, A.REJECT, "late"))
    assert error.status == 409 and error.code == "already_decided"


@pytest.mark.asyncio
async def test_partner_buying_on_own_project_self_approves(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w, requester=w.partner)
    assert approval.self_approval and approval.partner_id == w.partner == approval.requester_id
    mail = await session.scalar(select(EmailMessage).where(EmailMessage.ticket_id == ticket.id))
    assert "self-approval" in mail.body
    answer = await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert answer["action"] == "approved" and answer["self_approval"] is True
    assert await events(session, "p2p.approval_self_approved", ticket_number=ticket.ticket_number)
    assert not await events(session, "p2p.approval_approved", ticket_number=ticket.ticket_number)
    trace = await session.get(DecisionTrace, approval.trace_id)
    assert trace.resolution["self_approval"] is True


@pytest.mark.asyncio
async def test_reject_needs_a_reason_that_goes_to_the_requester(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    for empty in (None, "", "   "):
        error = await refused(A.decide(session, identity, w.partner, ticket.ticket_number, A.REJECT, empty))
        assert error.status == 422 and error.code == "reason_required"
    reason = "Not in this quarter; call me on 9876543210 or mail a.b@company.com"
    answer = await A.decide(session, identity, w.partner, ticket.ticket_number, A.REJECT, reason)
    assert answer["action"] == "rejected" and answer["ticket_status"] == "closed" and ticket.closed_at
    assert approval.reason == reason
    assert reason in (await notes(session, ticket, "customer"))[-1].body      # the requester reads the reason
    event = (await events(session, "p2p.approval_rejected", ticket_number=ticket.ticket_number))[0]
    assert "9876543210" not in event["reason"] and "@" not in event["reason"] and "3210" in event["reason"]
    assert "Not in this quarter" in event["reason"]


@pytest.mark.asyncio
async def test_only_the_approver_sees_or_decides(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    other = identity.add("other.partner@company.com")
    error = await refused(A.decide(session, identity, other, ticket.ticket_number, A.APPROVE))
    assert error.status == 404 and error.code == "approval_not_found"
    error = await refused(A.decide(session, identity, w.employee, ticket.ticket_number, A.APPROVE))
    assert error.status == 404
    assert await A.list_for_partner(session, other, "pending") == []
    mine = await A.list_for_partner(session, w.partner, "pending")
    assert [a["ticket_number"] for a in mine] == [ticket.ticket_number]
    assert mine[0]["amount"] == "160000.00" and mine[0]["requester_name"] and not mine[0]["on_hold"]
    assert approval.status == "pending"


@pytest.mark.asyncio
async def test_identity_down_at_approval_saves_nothing(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    identity.down = True
    with pytest.raises(IdentityUnavailable):
        await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert approval.status == "pending" and ticket.status == "awaiting_partner_approval"


# ---------------------------------------------------------------- exception route (Q4)
@pytest.mark.asyncio
async def test_owner_no_longer_partner_goes_to_the_exception_route(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    before = len(await notes(session, ticket))
    identity.people[w.partner]["is_partner"] = False
    error = await refused(A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE))
    assert error.status == 409 and error.code == "approval_exception" and error.keep
    assert approval.status == "pending" and approval.exception_reason == "owner_not_partner"
    added = (await notes(session, ticket))[before:]
    assert [n.note_type for n in added] == ["work", "customer"]
    assert "data admin must fix the project owner" in added[0].body
    assert "on hold" in added[1].body and "project owner must be fixed" in added[1].body
    assert all(r.status == "due" for r in await reminders(session, approval))   # timers keep running

    await refused(A.decide(session, identity, w.partner, ticket.ticket_number, A.REJECT, "no"))
    assert len(await notes(session, ticket)) == before + 2                       # notes once only
    seen = await events(session, "p2p.approval_exception", ticket_number=ticket.ticket_number)
    assert [e["first"] for e in seen] == [True, False] and seen[0]["reason"] == "owner_not_partner"
    assert (await A.list_for_partner(session, w.partner, "pending"))[0]["on_hold"] is True


@pytest.mark.asyncio
async def test_owner_changed_by_the_data_admin_is_an_exception_too(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    project = await session.get(Project, w.project.id)
    project.partner_user_id = identity.add("new.owner@company.com")
    await session.flush()
    error = await refused(A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE))
    assert error.code == "approval_exception" and approval.exception_reason == "owner_changed"


# ---------------------------------------------------------------- timers (P2P worker)
@pytest.mark.asyncio
async def test_daily_notes_then_closed_on_day_3(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    start = approval.sent_at
    customers = len(await notes(session, ticket, "customer"))

    assert await A.run_due(session, now=start + timedelta(hours=23)) == 0
    assert await A.run_due(session, now=start + timedelta(days=1, seconds=1)) == 1
    assert await A.run_due(session, now=start + timedelta(days=1, seconds=2)) == 0     # never twice
    assert await A.run_due(session, now=start + timedelta(days=2, seconds=1)) == 1
    reminder_notes = (await notes(session, ticket, "customer"))[customers:]
    assert len(reminder_notes) == 2
    assert all("has not approved yet" in n.body and "closes on day 3" in n.body for n in reminder_notes)
    assert [e["day"] for e in await events(session, "p2p.approval_reminder_sent",
                                           ticket_number=ticket.ticket_number)] == [1, 2]

    assert await A.run_due(session, now=start + timedelta(days=3, seconds=1)) == 1
    await session.refresh(ticket)
    await session.refresh(approval)
    assert ticket.status == "closed" and approval.status == "expired" and approval.decided_by == "bot"
    assert "did not approve it within 3 days" in (await notes(session, ticket, "customer"))[-1].body
    assert all(r.status == "done" for r in await reminders(session, approval))
    assert await events(session, "p2p.approval_expired", ticket_number=ticket.ticket_number)
    trace = await session.get(DecisionTrace, approval.trace_id)
    assert trace.resolution == {"decision": "expired"} and trace.decided_by_type == "bot"

    error = await refused(A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE))
    assert error.code == "already_decided"


@pytest.mark.asyncio
async def test_a_decision_stops_the_timers(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    await A.decide(session, identity, w.partner, ticket.ticket_number, A.APPROVE)
    assert await A.run_due(session, now=approval.sent_at + timedelta(days=4)) == 0
    assert ticket.status == "in_progress"


async def due_of_ticket(session, ticket) -> list[Reminder]:
    return list((await session.scalars(select(Reminder).where(Reminder.ticket_id == ticket.id,
                                                              Reminder.status == "due"))).all())


@pytest.mark.asyncio
async def test_round_one_reject_leaves_no_due_reminder(session, identity, world):
    """P2.3a (owner 28 Nov): a closed ticket keeps no timer."""
    w = world
    ticket, _ = await raise_ticket(session, identity, w)
    assert await due_of_ticket(session, ticket)
    await A.decide(session, identity, w.partner, ticket.ticket_number, A.REJECT, "not needed")
    assert ticket.status == "closed" and await due_of_ticket(session, ticket) == []


@pytest.mark.asyncio
async def test_round_one_expiry_leaves_no_due_reminder(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    await A.run_due(session, now=approval.expires_at + timedelta(seconds=1))
    await session.refresh(ticket)
    assert ticket.status == "closed" and await due_of_ticket(session, ticket) == []


@pytest.mark.asyncio
async def test_a_ticket_closed_another_way_cancels_its_reminders(session, identity, world):
    w = world
    ticket, approval = await raise_ticket(session, identity, w)
    await T.set_status(session, ticket, "cancelled", by="someone", by_type="person", reason="test")
    await session.flush()
    assert await A.run_due(session, now=approval.sent_at + timedelta(days=1, seconds=1)) == 0
    first = (await reminders(session, approval))[0]
    assert first.status == "cancelled"
    assert await events(session, "p2p.reminder_cancelled", ticket_number=ticket.ticket_number)


def test_mask_text_hides_ids_and_emails():
    text = mask_text("PAN ABCDE1234F, GSTIN 27ABCDE1234F1Z5, phone +91 98765 43210, mail x.y@corp.in. Thanks")
    assert "ABCDE1234F" not in text and "27ABCDE1234F1Z5" not in text and "98765" not in text
    assert "[email]" in text and "Thanks" in text and "234F" in text
    assert mask_text(None) is None and mask_text("plain words 2026") == "plain words 2026"
