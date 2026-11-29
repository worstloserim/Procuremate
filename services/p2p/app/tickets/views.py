"""Read views of tickets (docs/P2P_DESIGN.md sections 5, 8, 12).

  my_tickets()     the requester's own RT tickets with CUSTOMER notes only (work notes stay internal, section 12)
  list_tickets()   finance view: tickets with status, agent and age (procurement sees only procurement tickets)
  ticket_detail()  work and customer notes, status history, linked tickets, the RFQ panel (P2.1) with each
                   vendor's current quote (P2.2)
"""
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (EmailAttachment, EmailMessage, Item, Project, PurchaseOrder, Quote, QuoteField, Reminder, Requisition,
                        RequisitionLine, Rfq, RfqVendor, Selection, Sourcing, Task, Ticket, TicketLink, TicketNote,
                        TicketStatusHistory, Vendor)
from app.tools.errors import PurchaseError
from app.tools.ticket import CLOSED

LIST_LIMIT = 200

# U1 (owner 28 Nov): the ticket search. "RT0002534", "rt2534" and "2534" all mean RT0002534; "pt12" -> PT0000012.
# P3.2: FT and EX numbers too, and a pasted link ("…/#/p2p-tickets/RT0002534") counts as its last part.
_NUMBER_RE = re.compile(r"^\s*(RT|PT|FT|EX)?\s*0*(\d{1,7})\s*$", re.IGNORECASE)


def normalise_number(text: str | None) -> str | None:
    """A typed ticket number in its stored form, or None when it is not a ticket number (the list is then empty)."""
    text = (text or "").strip().split("?")[0].rstrip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    match = _NUMBER_RE.match(text)
    if not match:
        return None
    return f"{(match.group(1) or 'RT').upper()}{int(match.group(2)):07d}"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _age_hours(created: datetime) -> float:
    return round((datetime.now(timezone.utc) - created).total_seconds() / 3600, 1)


NON_CATALOGUE_UNIT = "each"


def line_item(line: RequisitionLine, item: Item | None) -> dict:
    """What was asked for: the catalogue item, or (P1.7) the requester's own item name and specification."""
    if item is not None:
        return {"item_code": item.item_code, "item_name": item.name, "unit": item.unit,
                "specification": line.specification, "in_catalogue": True}
    return {"item_code": None, "item_name": line.item_name, "unit": NON_CATALOGUE_UNIT,
            "specification": line.specification, "in_catalogue": False}


def _base():
    """Ticket + its request, first line, item (none for a P1.7 item), project, task and sourcing in one query."""
    return (select(Ticket, Requisition, RequisitionLine, Item, Project, Task, Sourcing)
            .join(Requisition, Requisition.id == Ticket.requisition_id)
            .join(RequisitionLine, (RequisitionLine.requisition_id == Requisition.id) & (RequisitionLine.line_no == 1))
            .outerjoin(Item, Item.id == RequisitionLine.item_id)
            .outerjoin(Project, Project.id == Requisition.project_id)
            .outerjoin(Task, Task.id == Requisition.task_id)
            .outerjoin(Sourcing, Sourcing.ticket_id == Ticket.id))


def sourcing_view(s: Sourcing | None) -> dict | None:
    """Procurement's progress on an item that is not in the catalogue (no vendor id: the code is shown by the
    finance view only)."""
    if s is None:
        return None
    if returned(s):   # P2.5a: the old vendor's price is history, never shown as the current cost
        price = {"unit_price": None, "total": None, "lead_time_days": None}
    else:
        price = {"unit_price": str(s.unit_price) if s.unit_price is not None else None,
                 "total": str(s.total) if s.total is not None else None, "lead_time_days": s.lead_time_days}
    return {"status": s.status, "wait_until": _iso(s.wait_until), "last_update_at": _iso(s.last_update_at),
            **price, "confirm_expires_at": _iso(s.confirm_expires_at), "reason": s.reason, "returned": returned(s)}


def returned(s: Sourcing) -> bool:
    """P2.5a: back to procurement (Q14). Vendor found always moves the sourcing out of 'open', so 'open' with a
    vendor means the vendor procurement found declined or sent no quote. The row keeps that vendor (history);
    Vendor found again replaces it."""
    return s.status == "open" and s.vendor_id is not None


async def previous_outcome(session: AsyncSession, s: Sourcing) -> str:
    """'declined' or 'no_quote': what the previous vendor did on the latest sourcing RFQ."""
    status = (await session.execute(
        select(RfqVendor.status).join(Rfq, Rfq.id == RfqVendor.rfq_id)
        .where(Rfq.ticket_id == s.ticket_id, Rfq.purpose == "sourcing", RfqVendor.vendor_id == s.vendor_id)
        .order_by(Rfq.round.desc()).limit(1))).scalar()
    return "declined" if status == "declined" else "no_quote"


def _summary(t: Ticket, r: Requisition, line: RequisitionLine, item: Item | None, p: Project | None,
             task: Task | None, s: Sourcing | None = None) -> dict:
    return {"ticket_number": t.ticket_number, "ticket_type": t.ticket_type, "status": t.status,
            "requester_id": str(t.requester_id),
            "assigned_agent_id": str(t.assigned_agent_id) if t.assigned_agent_id else None,
            "created_at": _iso(t.created_at), "updated_at": _iso(t.updated_at), "closed_at": _iso(t.closed_at),
            "age_hours": _age_hours(t.created_at),
            "next_due_reminder": None,   # filled from the reminders table by list_tickets / ticket_detail
            **line_item(line, item),
            "quantity": format(line.quantity.normalize(), "f"),
            "need_by": r.need_by.isoformat(), "delivery_location": r.delivery_location,
            "project_code": p.project_code if p else None, "task_code": task.task_code if task else None,
            "estimate_total": str(r.estimate_total) if r.estimate_total is not None else None,
            "no_vendor": r.no_vendor, "self_approval": r.self_approval, "source": r.source,
            "sourcing": sourcing_view(s)}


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


async def my_tickets(session: AsyncSession, requester_id: uuid.UUID, *, number: str | None = None) -> list[dict]:
    query = _base().where(Ticket.requester_id == requester_id, Ticket.ticket_type == "rt")
    if number is not None:             # U1: the search stays inside the requester's own tickets
        wanted = normalise_number(number)
        if wanted is None:
            return []
        query = query.where(Ticket.ticket_number == wanted)
    rows = (await session.execute(query.order_by(Ticket.created_at.desc()).limit(LIST_LIMIT))).all()
    notes = await _notes(session, [row[0].id for row in rows], customer_only=True)
    from app.supervisor import delivery as DELIVERY     # P3.1: what the requester has to confirm (no amounts)
    delivery = await DELIVERY.requester_views(session, [row[0] for row in rows])
    views = []
    for row in rows:
        s = _summary(*row)
        views.append({k: s[k] for k in ("ticket_number", "status", "created_at", "updated_at", "item_code",
                                         "item_name", "quantity", "unit", "need_by", "delivery_location",
                                         "project_code", "task_code", "estimate_total", "source",
                                         "specification", "sourcing")}
                     | {"customer_notes": notes.get(row[0].id, []), "delivery": delivery.get(row[0].id)})
    return views


async def next_due(session: AsyncSession, ticket_ids: list[uuid.UUID]) -> dict[uuid.UUID, datetime]:
    """The next due reminder per ticket, for the finance view (section 5; P1.6 reminders table)."""
    if not ticket_ids:
        return {}
    rows = await session.execute(select(Reminder.ticket_id, func.min(Reminder.due_at))
                                 .where(Reminder.ticket_id.in_(ticket_ids), Reminder.status == "due")
                                 .group_by(Reminder.ticket_id))
    return dict(rows.all())


def procurement_scope():
    """What procurement may see (P1.7): its PT tickets and the RT tickets of items that are not in the catalogue."""
    return or_(Ticket.ticket_type == "procurement",
               (Ticket.ticket_type == "rt") & (Requisition.source == "non_catalogue"))


async def list_tickets(session: AsyncSession, *, ticket_type: str | None, status: str | None,
                       agent_id: uuid.UUID | None, include_closed: bool, procurement_only: bool = False,
                       sourcing: bool = False, number: str | None = None) -> list[dict]:
    query = _base()
    if procurement_only:
        query = query.where(procurement_scope())
    if sourcing:                       # the "Sourcing" filter: items that are not in the catalogue
        query = query.where(Ticket.ticket_type == "rt", Requisition.source == "non_catalogue")
    if ticket_type:
        query = query.where(Ticket.ticket_type == ticket_type)
    if number is not None:             # U1: one ticket by number, open or closed, inside the same scope
        wanted = normalise_number(number)
        if wanted is None:
            return []
        query = query.where(Ticket.ticket_number == wanted)
    if status:
        query = query.where(Ticket.status == status)
    elif not include_closed and number is None:
        query = query.where(Ticket.status.not_in(CLOSED))
    if agent_id:
        query = query.where(Ticket.assigned_agent_id == agent_id)
    rows = (await session.execute(query.order_by(Ticket.created_at).limit(LIST_LIMIT))).all()
    ids = [row[0].id for row in rows]
    due = await next_due(session, ids)
    flags = await attention(session, [row[0] for row in rows])
    return [{**_summary(*row), "next_due_reminder": _iso(due.get(row[0].id)), "attention": flags.get(row[0].id, [])}
            for row in rows]


ATTENTION = ("recommended", "po_on_hold", "quote_needs_review", "po_date_needs_review", "invoice_needs_review",
             "delivery_unconfirmed", "exception_open", "return_pending", "payment_overdue")


async def attention(session: AsyncSession, tickets: list[Ticket]) -> dict[uuid.UUID, list[str]]:
    """U1 (owner decision Q4): what waits for a finance agent on each OPEN ticket, in batched read-only queries:
    the latest RFQ's selection is recommended or po_on_hold, a current quote of the latest RFQ needs review, or the
    vendor's PO reply needs review. P3.1: invoice_needs_review and delivery_unconfirmed (after day 4). Closed
    tickets have none."""
    ids = [t.id for t in tickets if t.status not in CLOSED]
    if not ids:
        return {}
    out: dict[uuid.UUID, set[str]] = {}
    latest: dict[uuid.UUID, tuple[int, uuid.UUID, str | None]] = {}
    rows = (await session.execute(select(Rfq.ticket_id, Rfq.round, Rfq.id, Selection.status)
                                  .outerjoin(Selection, Selection.rfq_id == Rfq.id)
                                  .where(Rfq.ticket_id.in_(ids)))).all()
    for ticket_id, round_no, rfq_id, sel_status in rows:
        if ticket_id not in latest or round_no > latest[ticket_id][0]:
            latest[ticket_id] = (round_no, rfq_id, sel_status)
    for ticket_id, (_, _, sel_status) in latest.items():
        if sel_status in ("recommended", "po_on_hold"):
            out.setdefault(ticket_id, set()).add(sel_status)
    latest_rfqs = [rfq_id for _, rfq_id, _ in latest.values()]
    if latest_rfqs:
        review = (await session.execute(select(Rfq.ticket_id).join(RfqVendor, RfqVendor.rfq_id == Rfq.id)
                                        .join(Quote, Quote.rfq_vendor_id == RfqVendor.id)
                                        .where(Rfq.id.in_(latest_rfqs), Quote.is_current.is_(True),
                                               Quote.status == "needs_review"))).scalars().all()
        for ticket_id in review:
            out.setdefault(ticket_id, set()).add("quote_needs_review")
    po_review = (await session.execute(select(PurchaseOrder.ticket_id)
                                       .where(PurchaseOrder.ticket_id.in_(ids),
                                              PurchaseOrder.delivery_date_status == "needs_review"))).scalars().all()
    for ticket_id in po_review:
        out.setdefault(ticket_id, set()).add("po_date_needs_review")
    # P3.1: an invoice to review, and a delivery the requester has not confirmed after the day-4 agent email
    from app.supervisor import delivery as DELIVERY
    from app.supervisor import invoices as INVOICES
    for ticket_id in await INVOICES.needs_review(session, ids):
        out.setdefault(ticket_id, set()).add("invoice_needs_review")
    for ticket_id in await DELIVERY.unconfirmed_after_alert(session, ids):
        out.setdefault(ticket_id, set()).add("delivery_unconfirmed")
    # P3.2: an open exception (on the RT and on the EX), and a return still to be recorded
    from app.supervisor import match as MATCH
    for ticket_id, flags in (await MATCH.attention(session, ids)).items():
        out.setdefault(ticket_id, set()).update(flags)
    # P4.1: an FT whose overdue alert went and that is not paid yet
    from app.supervisor import payments as PAYMENTS
    for ticket_id in await PAYMENTS.attention(session, ids):
        out.setdefault(ticket_id, set()).add("payment_overdue")
    return {k: [f for f in ATTENTION if f in v] for k, v in out.items()}


async def rfq_view(session: AsyncSession, ticket_id: uuid.UUID) -> dict | None:
    """The latest RFQ of a ticket for the finance view (P2.1): each vendor with status, sent and due time.
    No email addresses (the vendor page in Data admin has them)."""
    rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket_id).order_by(Rfq.round.desc()).limit(1))
    if rfq is None:
        return None
    rows = (await session.execute(select(RfqVendor, Vendor).join(Vendor, Vendor.id == RfqVendor.vendor_id)
                                  .where(RfqVendor.rfq_id == rfq.id).order_by(Vendor.vendor_code))).all()
    quotes = await _quotes(session, [r.id for r, _ in rows])
    selection = await session.scalar(select(Selection).where(Selection.rfq_id == rfq.id))
    now = datetime.now(timezone.utc)
    return {"round": rfq.round, "purpose": rfq.purpose, "status": rfq.status, "sent_at": _iso(rfq.sent_at),
            "due_at": _iso(rfq.due_at),
            "closed_at": _iso(rfq.closed_at), "selection": await selection_view(session, selection),
            "can_go_ahead": (rfq.status == "open" and now >= rfq.due_at
                             and (selection is None or selection.status == "no_usable_quote")),
            "vendors_mapped": rfq.vendors_mapped, "vendors_asked": rfq.vendors_asked, "min_quotes": rfq.min_quotes,
            "below_minimum": rfq.vendors_asked < rfq.min_quotes,
            "received": sum(1 for r, _ in rows if r.status == "replied"),
            "declined": sum(1 for r, _ in rows if r.status == "declined"),
            "vendors": [{"vendor_code": v.vendor_code, "vendor_name": v.name, "contact_person": v.contact_person,
                         # P4.1: the vendor's current rating (1-5, from paid orders; shown, never scored)
                         "vendor_rating": str(v.rating) if v.rating is not None else None,
                         "status": r.status, "reason": r.reason, "sent_at": _iso(r.sent_at),
                         "due_at": _iso(r.due_at), "replied_at": _iso(r.replied_at),
                         **quotes.get(r.id, {"quote": None, "earlier_replies": 0})} for r, v in rows]}


async def selection_view(session: AsyncSession, s: Selection | None) -> dict | None:
    """P2.3: the bot's recommendation and the agent's choice (finance view only; the requester never sees it)."""
    if s is None:
        return None

    async def code(quote_id):
        if quote_id is None:
            return None
        found = (await session.execute(select(Vendor.vendor_code).join(RfqVendor, RfqVendor.vendor_id == Vendor.id)
                                       .join(Quote, Quote.rfq_vendor_id == RfqVendor.id)
                                       .where(Quote.id == quote_id))).scalar()
        return found

    money = lambda v: str(v) if v is not None else None  # noqa: E731
    from app.supervisor.finalise import shown_increase_pct   # P3.1 fix 4: round 2 rounds UP, old rows too
    from app.agents.quote_explainer import explanation_view   # C4 (late import: no import cycle)
    return {"status": s.status, "trigger": s.trigger, "rule": s.rule, "meets_need_by": s.meets_need_by,
            "candidates": s.inputs or [], "recommended_at": _iso(s.recommended_at),
            "recommended_quote_id": str(s.recommended_quote_id) if s.recommended_quote_id else None,
            "recommended_vendor_code": await code(s.recommended_quote_id),
            "chosen_quote_id": str(s.chosen_quote_id) if s.chosen_quote_id else None,
            "chosen_vendor_code": await code(s.chosen_quote_id), "chosen_by": s.chosen_by,
            "chosen_at": _iso(s.chosen_at), "reason": s.reason, "amount_excl_gst": money(s.amount_excl_gst),
            "amount_incl_gst": money(s.amount_incl_gst), "approved_amount": money(s.approved_amount),
            "increase_pct": money(shown_increase_pct(s)), "quote_expires_at": _iso(s.quote_expires_at),
            # C4: the stored explanation of THIS recommendation (advice only; finance agents see the rfq view)
            "explanation": explanation_view(s)}


QUOTE_FIELD_ORDER = ("unit_price", "gst_percent", "total", "delivery_days", "validity_days", "payment_terms",
                     "currency")
QUOTE_LABELS = {"unit_price": "Unit price (excl. GST)", "gst_percent": "GST %", "total": "Total (incl. GST)",
                "delivery_days": "Delivery (days after PO)", "validity_days": "Validity (days)",
                "payment_terms": "Payment terms", "currency": "Currency"}


async def _quotes(session: AsyncSession, rfq_vendor_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """P2.2: the current quote of each RFQ vendor row (fields with source and check, flags, the PDF without its
    text) and how many earlier replies it replaced. No email address, no bank data (it was never stored)."""
    if not rfq_vendor_ids:
        return {}
    all_quotes = (await session.scalars(select(Quote).where(Quote.rfq_vendor_id.in_(rfq_vendor_ids))
                                        .order_by(Quote.created_at))).all()
    current = {q.rfq_vendor_id: q for q in all_quotes if q.is_current}
    ids = [q.id for q in current.values()]
    email_ids = [q.email_id for q in current.values()]
    fields: dict[uuid.UUID, list[QuoteField]] = {}
    for f in (await session.scalars(select(QuoteField).where(QuoteField.quote_id.in_(ids)))).all() if ids else []:
        fields.setdefault(f.quote_id, []).append(f)
    emails = {e.id: e for e in (await session.scalars(select(EmailMessage).where(EmailMessage.id.in_(email_ids))))
              .all()} if email_ids else {}
    files: dict[uuid.UUID, list[EmailAttachment]] = {}
    if email_ids:
        for a in (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id.in_(email_ids))
                                        .order_by(EmailAttachment.created_at))).all():
            files.setdefault(a.email_id, []).append(a)
    out = {}
    for row_id in rfq_vendor_ids:
        q = current.get(row_id)
        earlier = sum(1 for x in all_quotes if x.rfq_vendor_id == row_id and not x.is_current)
        if q is None:
            out[row_id] = {"quote": None, "earlier_replies": earlier}
            continue
        by_name = {f.field: f for f in fields.get(q.id, [])}
        email = emails.get(q.email_id)
        out[row_id] = {"earlier_replies": earlier, "quote": {
            "quote_id": str(q.id), "status": q.status, "flags": sorted(k for k, v in (q.flags or {}).items() if v),
            "received_at": _iso(email.created_at) if email else None, "read_at": _iso(q.read_at), "model": q.model,
            "missing_asked_at": _iso(q.missing_asked_at), "completed_at": _iso(q.completed_at),
            "completed_by": q.completed_by,
            "fields": [{"field": name, "label": QUOTE_LABELS[name], "value": by_name[name].value,
                        "source": by_name[name].source, "check": by_name[name].check_status,
                        "reason": by_name[name].reason} for name in QUOTE_FIELD_ORDER if name in by_name],
            "attachments": [{"id": str(a.id), "file_name": a.file_name, "size_bytes": a.size_bytes,
                             "pages": a.pages, "sha256": a.sha256, "stored": a.stored, "problem": a.problem}
                            for a in files.get(q.email_id, [])]}}
    return out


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
    link_rows = [{"ticket_number": o.ticket_number, "ticket_type": o.ticket_type, "link_type": link.link_type,
                  "role": "child" if link.child_ticket_id == o.id else "parent"} for link, o in links]
    if ticket.ticket_type == "exception":     # P3.2: an EX also names its request (the FT's parent RT)
        for link, o in links:
            if o.ticket_type != "finance_tracking":
                continue
            grand = (await session.execute(select(Ticket).join(TicketLink, TicketLink.parent_ticket_id == Ticket.id)
                                           .where(TicketLink.child_ticket_id == o.id))).scalars().first()
            if grand is not None:
                link_rows.append({"ticket_number": grand.ticket_number, "ticket_type": grand.ticket_type,
                                  "link_type": "finance_tracking", "role": "grandparent"})
    due = await next_due(session, [ticket.id])
    summary = _summary(*row)
    sourcing = row[-1]
    if sourcing is not None and sourcing.vendor_id:    # finance and procurement see which vendor was found
        vendor = await session.get(Vendor, sourcing.vendor_id)
        if returned(sourcing):                         # P2.5a: named as the previous vendor, not the current one
            summary["sourcing"] = {**summary["sourcing"], "previous_vendor_code": vendor.vendor_code,
                                   "previous_vendor_name": vendor.name,
                                   "previous_outcome": await previous_outcome(session, sourcing)}
        else:
            summary["sourcing"] = {**summary["sourcing"], "vendor_code": vendor.vendor_code,
                                   "vendor_name": vendor.name}
    return {**summary, "next_due_reminder": _iso(due.get(ticket.id)), "notes": notes,
            "rfq": await rfq_view(session, ticket.id),
            "status_history": [{"old_status": h.old_status, "new_status": h.new_status, "changed_by": h.changed_by,
                                "changed_by_type": h.changed_by_type,
                                "on_behalf_of": str(h.on_behalf_of) if h.on_behalf_of else None,
                                "reason": h.reason, "created_at": _iso(h.created_at)} for h in history],
            "links": link_rows}
