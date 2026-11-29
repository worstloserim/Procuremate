"""Ticket tool (docs/P2P_DESIGN.md sections 5, 10, 13): raises tickets, changes statuses, adds work and customer
notes, assigns by load. Plain code, no AI. Nothing here commits: the caller commits once, so each change and
its outbox event (and decision trace) are saved together (rule 10).

Who did it is always saved: changed_by / author_id is a user id or "bot"; on_behalf_of is the requester when
the bot acts for them (section 5: "who, on whose behalf, and when").
"""
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.models import FinanceAgent, Requisition, Ticket, TicketLink, TicketNote, TicketStatusHistory
from app.tickets.numbers import TYPE_PREFIX, next_ticket_number
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.tickets")

BOT = "bot"
STATUSES = ("new", "awaiting_procurement", "awaiting_requester_confirmation",   # P1.7 (owner decision Q2, 26 Nov)
            "awaiting_partner_approval", "awaiting_vendor_details", "in_progress", "pending", "closed", "cancelled")
CLOSED = ("closed", "cancelled")
NOTE_TYPES = ("work", "customer")
# P3.2: finance tracking (FT, child of the RT) and exception (EX, child of the FT) tickets
TICKET_TYPES = ("rt", "procurement", "finance_tracking", "exception")
CHILD_LINKS = {"finance_tracking": "finance_tracking", "exception": "exception"}
ASSIGN_LOCK = 50_501   # pg_advisory_xact_lock key: one assignment at a time, so two tickets never race


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _str(value) -> str | None:
    return None if value is None else str(value)


# ---------------------------------------------------------------- raise, status, notes, links
async def raise_ticket(session: AsyncSession, *, ticket_type: str, requisition: Requisition) -> Ticket:
    """A new ticket in status 'new', raised by the bot on behalf of the requester."""
    if ticket_type not in TICKET_TYPES:
        raise ValueError(f"ticket_type must be one of {TICKET_TYPES}")
    number = await next_ticket_number(session, TYPE_PREFIX[ticket_type])
    ticket = Ticket(ticket_number=number, ticket_type=ticket_type, requisition_id=requisition.id,
                    requester_id=requisition.requester_id, status="new")
    session.add(ticket)
    await session.flush()
    session.add(TicketStatusHistory(ticket_id=ticket.id, old_status=None, new_status="new", changed_by=BOT,
                                    changed_by_type="bot", on_behalf_of=requisition.requester_id,
                                    reason="ticket raised"))
    publish(session, "p2p.ticket_raised", ticket_number=number, ticket_type=ticket_type, status="new",
            requisition_id=str(requisition.id), requester_id=str(requisition.requester_id),
            by=BOT, on_behalf_of=str(requisition.requester_id))
    log.info("ticket_raised", extra={"ticket_type": ticket_type, "ticket": number})
    return ticket


async def set_status(session: AsyncSession, ticket: Ticket, new_status: str, *, by: str, by_type: str,
                     reason: str, on_behalf_of: uuid.UUID | None = None) -> bool:
    """Returns False when the ticket already has this status (nothing written)."""
    if new_status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    old = ticket.status
    if old == new_status:
        return False
    ticket.status, ticket.updated_at = new_status, _now()
    if new_status in CLOSED:
        ticket.closed_at = ticket.updated_at
    session.add(TicketStatusHistory(ticket_id=ticket.id, old_status=old, new_status=new_status, changed_by=by,
                                    changed_by_type=by_type, on_behalf_of=on_behalf_of, reason=reason))
    publish(session, "p2p.ticket_status_changed", ticket_number=ticket.ticket_number, old_status=old,
            new_status=new_status, by=by, by_type=by_type, on_behalf_of=_str(on_behalf_of), reason=reason)
    if ticket.ticket_type == "rt" and new_status in CLOSED:
        await _cancel_unpaid_ft(session, ticket)
    return True


async def _cancel_unpaid_ft(session: AsyncSession, rt: Ticket) -> None:
    """P4.1 (owner decision 29 Nov): the FT opens at the approval, so an RT that closes WITHOUT a purchase order
    (round-2 reject or expiry, all vendors declined) leaves an FT with nothing to pay: it is cancelled. After a PO
    an RT closes only through the match or an agent decision, and its FT stays open for the payment."""
    from app.models import PurchaseOrder
    if await session.scalar(select(PurchaseOrder.id).where(PurchaseOrder.ticket_id == rt.id)) is not None:
        return
    for ft in await children(session, rt, "finance_tracking"):
        if ft.status in CLOSED:
            continue
        await add_note(session, ft, "work", f"{rt.ticket_number} closed before a purchase order was raised; nothing "
                                            "to pay. This finance tracking ticket is cancelled.",
                       author_id=BOT, author_type="bot", on_behalf_of=rt.requester_id)
        await set_status(session, ft, "cancelled", by=BOT, by_type="bot", reason="no purchase order",
                         on_behalf_of=rt.requester_id)
        log.info("ft_cancelled", extra={"ticket": ft.ticket_number})


async def add_note(session: AsyncSession, ticket: Ticket, note_type: str, body: str, *, author_id: str,
                   author_type: str, on_behalf_of: uuid.UUID | None = None) -> TicketNote:
    """Customer notes are queued for email (requester, reporting manager in CC; the mail batch sends them).
    Work notes are never emailed (section 12). The audit event has no note text (section 13)."""
    if note_type not in NOTE_TYPES:
        raise ValueError(f"note_type must be one of {NOTE_TYPES}")
    note = TicketNote(ticket_id=ticket.id, note_type=note_type, body=body, author_id=author_id,
                      author_type=author_type, on_behalf_of=on_behalf_of,
                      email_status="queued" if note_type == "customer" else None)
    session.add(note)
    await session.flush()
    publish(session, "p2p.note_added", ticket_number=ticket.ticket_number, note_id=note.id, note_type=note_type,
            author_id=author_id, author_type=author_type, on_behalf_of=_str(on_behalf_of))
    return note


async def link(session: AsyncSession, parent: Ticket, child: Ticket, link_type: str) -> None:
    session.add(TicketLink(parent_ticket_id=parent.id, child_ticket_id=child.id, link_type=link_type))
    publish(session, "p2p.tickets_linked", parent=parent.ticket_number, child=child.ticket_number,
            link_type=link_type)


async def raise_child(session: AsyncSession, parent: Ticket, ticket_type: str, *, reason: str) -> Ticket:
    """P3.2: an FT ticket under its RT, or an EX ticket under its FT. Same purchase (requisition, requester), the
    parent's finance agent, status in_progress, linked to the parent. Nothing commits."""
    if ticket_type not in CHILD_LINKS:
        raise ValueError(f"child ticket_type must be one of {tuple(CHILD_LINKS)}")
    requisition = await session.get(Requisition, parent.requisition_id)
    child = await raise_ticket(session, ticket_type=ticket_type, requisition=requisition)
    if parent.assigned_agent_id is not None:
        child.assigned_agent_id, child.assigned_at = parent.assigned_agent_id, _now()
        publish(session, "p2p.ticket_assigned", ticket_number=child.ticket_number, from_agent=None,
                to_agent=str(parent.assigned_agent_id), reason=f"same agent as {parent.ticket_number}", by=BOT,
                trace_id=None)
    await set_status(session, child, "in_progress", by=BOT, by_type="bot", reason=reason,
                     on_behalf_of=parent.requester_id)
    await link(session, parent, child, CHILD_LINKS[ticket_type])
    await session.flush()
    return child


async def children(session: AsyncSession, parent: Ticket, link_type: str | None = None) -> list[Ticket]:
    query = (select(Ticket).join(TicketLink, TicketLink.child_ticket_id == Ticket.id)
             .where(TicketLink.parent_ticket_id == parent.id).order_by(Ticket.created_at))
    if link_type:
        query = query.where(TicketLink.link_type == link_type)
    return list((await session.scalars(query)).all())


# ---------------------------------------------------------------- assignment by load (section 5)
async def _agent_load(session: AsyncSession) -> list[dict]:
    """Active agents with the P2P skill, fewest open tickets first; a tie goes to the agent assigned least
    recently (never assigned = first). user_id last, so the order is always the same.
    P3.2: only RT tickets count (FT tickets stay open until payment and EX tickets follow their RT)."""
    open_count = (select(func.count(Ticket.id))
                  .where(Ticket.assigned_agent_id == FinanceAgent.user_id, Ticket.status.not_in(CLOSED),
                         Ticket.ticket_type == "rt")
                  .correlate(FinanceAgent).scalar_subquery())
    last = (select(func.max(Ticket.assigned_at)).where(Ticket.assigned_agent_id == FinanceAgent.user_id)
            .correlate(FinanceAgent).scalar_subquery())
    rows = await session.execute(
        select(FinanceAgent.user_id, open_count.label("open"), last.label("last"))
        .where(FinanceAgent.status == "active", FinanceAgent.p2p_skill.is_(True))
        .order_by(open_count, last.asc().nulls_first(), FinanceAgent.user_id))
    return [{"agent": r.user_id, "open_tickets": r.open, "last_assigned_at": r.last} for r in rows.all()]


async def _role_ok(identity: IdentityClient, user_id: uuid.UUID) -> bool:
    """Re-check in Identity at assignment time (CLAUDE.md open item): a revoked role does not update
    finance_agents. IdentityUnavailable is NOT caught: nothing is saved (fail closed)."""
    person = await identity.hierarchy(user_id)
    return bool(person and person.get("is_active") and person.get("is_finance_agent"))


async def assign_by_load(session: AsyncSession, identity: IdentityClient, ticket: Ticket,
                         *, project_code: str | None = None) -> uuid.UUID | None:
    """Pick the agent, save it with its decision trace and outbox event. Skipped: the requester themself
    (section 12: nobody works their own purchase) and agents who fail the Identity check.
    Nobody left -> the ticket stays unassigned with a work note, so a person assigns it."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ASSIGN_LOCK})
    candidates = await _agent_load(session)
    chosen, skipped = None, []
    for c in candidates:
        if c["agent"] == ticket.requester_id:
            skipped.append({"agent": str(c["agent"]), "reason": "is_requester"})
        elif not await _role_ok(identity, c["agent"]):
            skipped.append({"agent": str(c["agent"]), "reason": "finance_agent_role_missing"})
            log.warning("finance_agent_skipped", extra={"ticket": ticket.ticket_number, "reason": "role_missing"})
        else:
            chosen = c["agent"]
            break

    links = [("ticket", ticket.ticket_number)] + ([("project", project_code)] if project_code else [])
    trace = await record_trace(
        session, kind="ticket_assigned", trigger="ticket_raised",
        context={"ticket": ticket.ticket_number,
                 "candidates": [{"agent": str(c["agent"]), "open_tickets": c["open_tickets"],
                                 "last_assigned_at": c["last_assigned_at"].isoformat() if c["last_assigned_at"]
                                 else None} for c in candidates],
                 "skipped": skipped},
        proposal={"agent": _str(chosen), "rule": "fewest_open_tickets_then_least_recently_assigned"},
        resolution={"agent": _str(chosen), "assigned": chosen is not None},
        decided_by=BOT, decided_by_type="bot", links=links)

    if chosen is None:
        await add_note(session, ticket, "work", "No active finance agent with the P2P skill is available. "
                                                "Please assign this ticket.", author_id=BOT, author_type="bot")
        log.warning("ticket_unassigned", extra={"ticket": ticket.ticket_number, "candidates": len(candidates)})
        return None

    ticket.assigned_agent_id, ticket.assigned_at, ticket.updated_at = chosen, _now(), _now()
    publish(session, "p2p.ticket_assigned", ticket_number=ticket.ticket_number, from_agent=None,
            to_agent=str(chosen), reason="assignment by load", by=BOT, trace_id=str(trace.id))
    log.info("ticket_assigned", extra={"ticket": ticket.ticket_number, "by": "bot"})
    return chosen


async def parent_of(session: AsyncSession, child: Ticket) -> Ticket | None:
    return await session.scalar(select(Ticket).join(TicketLink, TicketLink.parent_ticket_id == Ticket.id)
                                .where(TicketLink.child_ticket_id == child.id))


async def reassignable(session: AsyncSession, ticket: Ticket) -> bool:
    """An open RT; or (owner decision 29 Nov, after P4.1) an open FT whose RT is closed or cancelled. While the RT
    is open its FT and EX follow the RT; an EX is never reassigned alone."""
    if ticket.status in CLOSED:
        return False
    if ticket.ticket_type == "rt":
        return True
    if ticket.ticket_type == "finance_tracking":
        rt = await parent_of(session, ticket)
        return rt is not None and rt.status in CLOSED
    return False


async def reassign(session: AsyncSession, identity: IdentityClient, ticket: Ticket, to_agent: uuid.UUID, *,
                   actor: uuid.UUID, reason: str) -> bool:
    """An agent moves the ticket to another agent (section 5). Returns False when it is already theirs.
    An RT moves its open FT and EX with it. Owner decision 29 Nov: once the RT is closed or cancelled, an open FT
    (and its open EX) can be reassigned on its own, with the same rules; the new agent then does the payment."""
    if ticket.ticket_type == "finance_tracking":
        rt = await parent_of(session, ticket)
        if ticket.status not in CLOSED and (rt is None or rt.status not in CLOSED):
            raise PurchaseError(422, "follows_rt", f"{ticket.ticket_number} follows its request"
                                                   f"{' ' + rt.ticket_number if rt else ''}: reassign the RT.")
    elif ticket.ticket_type != "rt":
        raise PurchaseError(422, "not_assignable", "Only RT tickets (and FT tickets of closed requests) are "
                                                   "assigned to finance agents.")
    if ticket.status in CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {ticket.ticket_number} is {ticket.status}.")
    if to_agent == ticket.assigned_agent_id:
        return False
    if to_agent == ticket.requester_id:
        raise PurchaseError(422, "is_requester", "A finance agent cannot work on their own purchase request.")
    agent = await session.get(FinanceAgent, to_agent)
    if agent is None or agent.status != "active" or not agent.p2p_skill:
        raise PurchaseError(422, "agent_not_available",
                            "This person is not an active finance agent with the P2P skill.")
    if not await _role_ok(identity, to_agent):
        raise PurchaseError(422, "not_finance_agent",
                            "This person no longer has the finance support agent role.")

    old = ticket.assigned_agent_id
    trace = await record_trace(
        session, kind="ticket_reassigned", trigger="agent_request",
        context={"ticket": ticket.ticket_number, "from_agent": _str(old)},
        proposal={"agent": str(to_agent)}, resolution={"agent": str(to_agent), "reason": reason},
        decided_by=str(actor), decided_by_type="person", links=[("ticket", ticket.ticket_number)])
    ticket.assigned_agent_id, ticket.assigned_at, ticket.updated_at = to_agent, _now(), _now()
    await add_note(session, ticket, "work", f"Ticket reassigned. Reason: {reason}", author_id=str(actor),
                   author_type="person")
    publish(session, "p2p.ticket_assigned", ticket_number=ticket.ticket_number, from_agent=_str(old),
            to_agent=str(to_agent), reason=reason, by=str(actor), trace_id=str(trace.id))
    log.info("ticket_assigned", extra={"ticket": ticket.ticket_number, "by": "person"})
    # P3.2: the open FT and EX tickets of this purchase follow the RT; an FT reassigned on its own (closed RT)
    # takes its open EX with it
    followers = []
    if ticket.ticket_type == "rt":
        for ft in await children(session, ticket, "finance_tracking"):
            followers += [ft, *await children(session, ft, "exception")]
    else:
        followers = await children(session, ticket, "exception")
    if followers:
        for child in followers:
            if child.status in CLOSED or child.assigned_agent_id == to_agent:
                continue
            was = child.assigned_agent_id
            child.assigned_agent_id, child.assigned_at, child.updated_at = to_agent, _now(), _now()
            await add_note(session, child, "work", f"Follows {ticket.ticket_number}: reassigned. Reason: {reason}",
                           author_id=str(actor), author_type="person")
            publish(session, "p2p.ticket_assigned", ticket_number=child.ticket_number, from_agent=_str(was),
                    to_agent=str(to_agent), reason=f"follows {ticket.ticket_number}", by=str(actor),
                    trace_id=str(trace.id))
    return True
