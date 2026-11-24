"""Ticket tool (P1.4): PT numbers, status history, notes, assignment by load, reassign."""
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.clients.identity import IdentityUnavailable
from app.models import DecisionTrace, Requisition, Ticket, TicketNote, TicketStatusHistory, TraceLink
from app.tickets.numbers import format_ticket_number, next_procurement_number
from app.tools import ticket as T
from app.tools.errors import PurchaseError
from tests.purchase_data import TOMORROW, events, make_agent, only_these_agents, tag


async def make_request(session, requester):
    req = Requisition(request_id=f"t-{tag()}", requester_id=requester, need_by=datetime.fromisoformat(TOMORROW).date(),
                      delivery_location="HQ", no_vendor=True)
    session.add(req)
    await session.flush()
    return req


async def rt_ticket(session, identity, requester=None):
    requester = requester or identity.add_employee(f"r{tag()}@company.com", reporting_partner=None)
    return await T.raise_ticket(session, ticket_type="rt", requisition=await make_request(session, requester))


def test_procurement_numbers_use_pt_prefix():
    assert format_ticket_number(1, "PT") == "PT0000001"


@pytest.mark.asyncio
async def test_procurement_sequence(session):
    first, second = await next_procurement_number(session), await next_procurement_number(session)
    assert re.match(r"^PT\d{7}$", first) and int(second[2:]) == int(first[2:]) + 1
    row = (await session.execute(text(
        "SELECT cycle, max_value FROM pg_sequences WHERE sequencename = 'proc_ticket_seq'"))).one()
    assert row.cycle is False and row.max_value == 9_999_999


@pytest.mark.asyncio
async def test_raise_status_and_notes_are_recorded_with_who(session, identity):
    ticket = await rt_ticket(session, identity)
    assert re.match(r"^RT\d{7}$", ticket.ticket_number) and ticket.status == "new"
    assert await T.set_status(session, ticket, "awaiting_partner_approval", by="bot", by_type="bot",
                              reason="confirmed", on_behalf_of=ticket.requester_id)
    assert not await T.set_status(session, ticket, "awaiting_partner_approval", by="bot", by_type="bot", reason="x")
    work = await T.add_note(session, ticket, "work", "internal", author_id="bot", author_type="bot")
    customer = await T.add_note(session, ticket, "customer", "hello", author_id="bot", author_type="bot")
    assert work.email_status is None and customer.email_status == "queued"

    history = (await session.scalars(select(TicketStatusHistory).where(TicketStatusHistory.ticket_id == ticket.id)
                                     .order_by(TicketStatusHistory.id))).all()
    assert [(h.old_status, h.new_status) for h in history] == [(None, "new"), ("new", "awaiting_partner_approval")]
    assert history[1].on_behalf_of == ticket.requester_id

    assert await events(session, "p2p.ticket_raised", ticket_number=ticket.ticket_number)
    assert len(await events(session, "p2p.ticket_status_changed", ticket_number=ticket.ticket_number)) == 1
    notes = await events(session, "p2p.note_added", ticket_number=ticket.ticket_number)
    assert [n["note_type"] for n in notes] == ["work", "customer"]
    assert all("body" not in n for n in notes)            # note text stays in the P2P database (section 13)

    with pytest.raises(ValueError):
        await T.set_status(session, ticket, "approved", by="bot", by_type="bot", reason="x")


@pytest.mark.asyncio
async def test_database_refuses_an_emailed_work_note(session, identity):
    ticket = await rt_ticket(session, identity)
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            session.add(TicketNote(ticket_id=ticket.id, note_type="work", body="x", author_id="bot",
                                   author_type="bot", email_status="queued"))
            await session.flush()


@pytest.mark.asyncio
async def test_assignment_goes_to_fewest_open_then_least_recently_assigned(session, identity):
    await only_these_agents(session)
    busy = await make_agent(session, identity)
    recent = await make_agent(session, identity)
    idle = await make_agent(session, identity)
    now = datetime.now(timezone.utc)
    # busy has 2 open tickets; recent and idle have 1 each, but recent was assigned later
    for agent, when in ((busy, now - timedelta(days=5)), (busy, now - timedelta(days=4)),
                        (recent, now - timedelta(hours=1)), (idle, now - timedelta(days=3))):
        t = await rt_ticket(session, identity)
        t.assigned_agent_id, t.assigned_at = agent, when
    closed = await rt_ticket(session, identity)                    # closed tickets do not count
    closed.assigned_agent_id, closed.assigned_at, closed.status = idle, now - timedelta(days=10), "closed"
    await session.flush()

    ticket = await rt_ticket(session, identity)
    assert await T.assign_by_load(session, identity, ticket) == idle
    # idle's newest assignment is now the latest, and it has 2 open tickets: recent is next
    nxt = await rt_ticket(session, identity)
    assert await T.assign_by_load(session, identity, nxt) == recent

    payload = (await events(session, "p2p.ticket_assigned", ticket_number=ticket.ticket_number))[0]
    assert payload["to_agent"] == str(idle) and payload["from_agent"] is None and payload["by"] == "bot"
    trace = await session.get(DecisionTrace, uuid.UUID(payload["trace_id"]))
    assert trace.kind == "ticket_assigned" and trace.decided_by_type == "bot"
    assert trace.resolution == {"agent": str(idle), "assigned": True}
    links = (await session.scalars(select(TraceLink).where(TraceLink.trace_id == trace.id))).all()
    assert ("ticket", ticket.ticket_number) in {(l.entity_type, l.entity_id) for l in links}


@pytest.mark.asyncio
async def test_assignment_skips_away_no_skill_revoked_role_and_the_requester(session, identity):
    await only_these_agents(session)
    await make_agent(session, identity, status="away")
    await make_agent(session, identity, skill=False)
    revoked = await make_agent(session, identity, role=False)          # role removed in Identity
    requester_agent = await make_agent(session, identity)
    good = await make_agent(session, identity)
    # give `good` one open ticket so the others (0 open) are tried first
    t = await rt_ticket(session, identity)
    t.assigned_agent_id, t.assigned_at = good, datetime.now(timezone.utc)
    await session.flush()

    ticket = await rt_ticket(session, identity, requester=requester_agent)
    assert await T.assign_by_load(session, identity, ticket) == good
    payload = (await events(session, "p2p.ticket_assigned", ticket_number=ticket.ticket_number))[0]
    trace = await session.get(DecisionTrace, uuid.UUID(payload["trace_id"]))
    skipped = {s["agent"]: s["reason"] for s in trace.context["skipped"]}
    assert skipped == {str(revoked): "finance_agent_role_missing", str(requester_agent): "is_requester"}


@pytest.mark.asyncio
async def test_nobody_available_leaves_the_ticket_unassigned_with_a_work_note(session, identity):
    await only_these_agents(session)
    await make_agent(session, identity, role=False)
    ticket = await rt_ticket(session, identity)
    assert await T.assign_by_load(session, identity, ticket) is None
    assert ticket.assigned_agent_id is None
    notes = (await session.scalars(select(TicketNote).where(TicketNote.ticket_id == ticket.id))).all()
    assert [n.note_type for n in notes] == ["work"] and "assign" in notes[0].body
    assert not await events(session, "p2p.ticket_assigned", ticket_number=ticket.ticket_number)


@pytest.mark.asyncio
async def test_assignment_fails_closed_when_identity_is_down(session, identity):
    await only_these_agents(session)
    await make_agent(session, identity)
    ticket = await rt_ticket(session, identity)
    identity.down = True
    with pytest.raises(IdentityUnavailable):
        await T.assign_by_load(session, identity, ticket)


@pytest.mark.asyncio
async def test_reassign_rules(session, identity):
    await only_these_agents(session)
    first, second = await make_agent(session, identity), await make_agent(session, identity)
    away = await make_agent(session, identity, status="away")
    ticket = await rt_ticket(session, identity)
    ticket.assigned_agent_id = first
    await session.flush()

    async def refused(agent):
        with pytest.raises(PurchaseError) as error:
            await T.reassign(session, identity, ticket, agent, actor=first, reason="leave")
        return error.value.code

    assert await refused(away) == "agent_not_available"
    assert await refused(ticket.requester_id) == "is_requester"
    identity.people[second]["is_finance_agent"] = False
    assert await refused(second) == "not_finance_agent"
    identity.people[second]["is_finance_agent"] = True

    assert not await T.reassign(session, identity, ticket, first, actor=first, reason="same")
    assert await T.reassign(session, identity, ticket, second, actor=first, reason="on leave")
    assert ticket.assigned_agent_id == second
    payload = (await events(session, "p2p.ticket_assigned", ticket_number=ticket.ticket_number))[-1]
    assert payload == {**payload, "from_agent": str(first), "to_agent": str(second), "reason": "on leave",
                       "by": str(first)}
    trace = await session.get(DecisionTrace, uuid.UUID(payload["trace_id"]))
    assert trace.kind == "ticket_reassigned" and trace.decided_by == str(first) and trace.decided_by_type == "person"

    ticket.status = "closed"
    assert await refused(first) == "ticket_closed"
    pt = await T.raise_ticket(session, ticket_type="procurement",
                              requisition=await session.get(Requisition, ticket.requisition_id))
    with pytest.raises(PurchaseError) as error:
        await T.reassign(session, identity, pt, second, actor=first, reason="x")
    assert error.value.code == "not_assignable"
    assert (await session.scalar(select(Ticket).where(Ticket.id == pt.id))).ticket_number.startswith("PT")
