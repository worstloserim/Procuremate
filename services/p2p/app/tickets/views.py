"""Read views of tickets (docs/P2P_DESIGN.md sections 5, 8, 12).

  my_tickets()     the requester's own RT tickets with CUSTOMER notes only (work notes stay internal, section 12)
  list_tickets()   finance view: tickets with status, agent and age (procurement sees only procurement tickets)
  ticket_detail()  work and customer notes, status history, linked tickets
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (Item, Project, Reminder, Requisition, RequisitionLine, Task, Ticket, TicketLink,
                        TicketNote, TicketStatusHistory)
from app.tools.errors import PurchaseError
from app.tools.ticket import CLOSED

LIST_LIMIT = 200


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _age_hours(created: datetime) -> float:
    return round((datetime.now(timezone.utc) - created).total_seconds() / 3600, 1)


def _base():
    """Ticket + its request, first line, item, project and task in one query."""
    return (select(Ticket, Requisition, RequisitionLine, Item, Project, Task)
            .join(Requisition, Requisition.id == Ticket.requisition_id)
            .join(RequisitionLine, (RequisitionLine.requisition_id == Requisition.id) & (RequisitionLine.line_no == 1))
            .join(Item, Item.id == RequisitionLine.item_id)
            .outerjoin(Project, Project.id == Requisition.project_id)
            .outerjoin(Task, Task.id == Requisition.task_id))


def _summary(t: Ticket, r: Requisition, line: RequisitionLine, item: Item, p: Project | None,
             task: Task | None) -> dict:
    return {"ticket_number": t.ticket_number, "ticket_type": t.ticket_type, "status": t.status,
            "requester_id": str(t.requester_id),
            "assigned_agent_id": str(t.assigned_agent_id) if t.assigned_agent_id else None,
            "created_at": _iso(t.created_at), "updated_at": _iso(t.updated_at), "closed_at": _iso(t.closed_at),
            "age_hours": _age_hours(t.created_at),
            "next_due_reminder": None,   # filled from the reminders table by list_tickets / ticket_detail
            "item_code": item.item_code, "item_name": item.name,
            "quantity": format(line.quantity.normalize(), "f"), "unit": item.unit,
            "need_by": r.need_by.isoformat(), "delivery_location": r.delivery_location,
            "project_code": p.project_code if p else None, "task_code": task.task_code if task else None,
            "estimate_total": str(r.estimate_total) if r.estimate_total is not None else None,
            "no_vendor": r.no_vendor, "self_approval": r.self_approval}


def note_view(n: TicketNote) -> dict:
    return {"id": n.id, "note_type": n.note_type, "body": n.body, "author_id": n.author_id,
            "author_type": n.author_type, "email_status": n.email_status, "created_at": _iso(n.created_at)}


async def _notes(session: AsyncSession, ticket_ids: list[uuid.UUID], customer_only: bool) -> dict:
    query = select(TicketNote).where(TicketNote.ticket_id.in_(ticket_ids)).order_by(TicketNote.id)
    if customer_only:
        query = query.where(TicketNote.note_type == "customer")
    by_ticket: dict[uuid.UUID, list[dict]] = {}
    for n in (await session.scalars(query)).all():
        view = note_view(n)
        if customer_only:   # the requester sees the text and the time, not internal fields
            view = {"body": view["body"], "created_at": view["created_at"]}
        by_ticket.setdefault(n.ticket_id, []).append(view)
    return by_ticket


async def my_tickets(session: AsyncSession, requester_id: uuid.UUID) -> list[dict]:
    rows = (await session.execute(_base().where(Ticket.requester_id == requester_id, Ticket.ticket_type == "rt")
                                  .order_by(Ticket.created_at.desc()).limit(LIST_LIMIT))).all()
    notes = await _notes(session, [row[0].id for row in rows], customer_only=True)
    views = []
    for row in rows:
        s = _summary(*row)
        views.append({k: s[k] for k in ("ticket_number", "status", "created_at", "updated_at", "item_code",
                                         "item_name", "quantity", "unit", "need_by", "delivery_location",
                                         "project_code", "task_code", "estimate_total")}
                     | {"customer_notes": notes.get(row[0].id, [])})
    return views


async def next_due(session: AsyncSession, ticket_ids: list[uuid.UUID]) -> dict[uuid.UUID, datetime]:
    """The next due reminder per ticket, for the finance view (section 5; P1.6 reminders table)."""
    if not ticket_ids:
        return {}
    rows = await session.execute(select(Reminder.ticket_id, func.min(Reminder.due_at))
                                 .where(Reminder.ticket_id.in_(ticket_ids), Reminder.status == "due")
                                 .group_by(Reminder.ticket_id))
    return dict(rows.all())


async def list_tickets(session: AsyncSession, *, ticket_type: str | None, status: str | None,
                       agent_id: uuid.UUID | None, include_closed: bool) -> list[dict]:
    query = _base()
    if ticket_type:
        query = query.where(Ticket.ticket_type == ticket_type)
    if status:
        query = query.where(Ticket.status == status)
    elif not include_closed:
        query = query.where(Ticket.status.not_in(CLOSED))
    if agent_id:
        query = query.where(Ticket.assigned_agent_id == agent_id)
    rows = (await session.execute(query.order_by(Ticket.created_at).limit(LIST_LIMIT))).all()
    due = await next_due(session, [row[0].id for row in rows])
    return [{**_summary(*row), "next_due_reminder": _iso(due.get(row[0].id))} for row in rows]


async def get_ticket(session: AsyncSession, number: str, *, lock: bool = False) -> Ticket:
    query = select(Ticket).where(Ticket.ticket_number == number.strip().upper())
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    ticket = await session.scalar(query)
    if ticket is None:
        raise PurchaseError(404, "ticket_not_found", f"Ticket {number} does not exist.")
    return ticket


async def ticket_detail(session: AsyncSession, ticket: Ticket) -> dict:
    row = (await session.execute(_base().where(Ticket.id == ticket.id))).one()
    notes = (await _notes(session, [ticket.id], customer_only=False)).get(ticket.id, [])
    history = (await session.scalars(select(TicketStatusHistory).where(TicketStatusHistory.ticket_id == ticket.id)
                                     .order_by(TicketStatusHistory.id))).all()
    other = aliased(Ticket)
    links = (await session.execute(
        select(TicketLink, other).join(other, or_(
            (TicketLink.child_ticket_id == other.id) & (TicketLink.parent_ticket_id == ticket.id),
            (TicketLink.parent_ticket_id == other.id) & (TicketLink.child_ticket_id == ticket.id))))).all()
    due = await next_due(session, [ticket.id])
    return {**_summary(*row), "next_due_reminder": _iso(due.get(ticket.id)), "notes": notes,
            "status_history": [{"old_status": h.old_status, "new_status": h.new_status, "changed_by": h.changed_by,
                                "changed_by_type": h.changed_by_type,
                                "on_behalf_of": str(h.on_behalf_of) if h.on_behalf_of else None,
                                "reason": h.reason, "created_at": _iso(h.created_at)} for h in history],
            "links": [{"ticket_number": o.ticket_number, "ticket_type": o.ticket_type, "link_type": link.link_type,
                       "role": "child" if link.child_ticket_id == o.id else "parent"} for link, o in links]}
