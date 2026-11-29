"""Supervisor, stage 6 first part: request for quotation, RFQ out (docs/P2P_DESIGN.md sections 4, 6, 7, 12, 13;
Batch P2.1, owner decisions 27 Nov). Plain rules, no AI: the emails are fixed templates.

  send_rfqs()  called by approval.decide() when the partner approves a catalogue request (same transaction).
               One email per active mapped vendor, to its quote email, the assigned finance agent in CC, asking
               for the latest quotation within 24 hours. One rfqs row, one rfq_vendors row per vendor.
               - fewer than MIN_QUOTES (3) vendors asked: sent to those we have, the agent gets a work note and an
                 email (add vendors or go ahead; section 6). No PT ticket.
               - a vendor without a quote email: row not_sent (no_quote_email), named in the work note; it counts
                 against the minimum.
               - vendors see only their own RFQ (section 12) and only the delivery CITY of a company address.
  run_one()    the P2P worker (approval.run_due dispatches here by kind). Calendar hours / TIME_SCALE.
               - rfq_vendor_reminder (18 h): vendors still "sent" get "quote due in 6 hours", agent in CC.
               - rfq_agent_check (24 h): if any vendor is still "sent", the agent gets "these quotes arrived
                 (n of m), can we go ahead?" and a work note. P2.2: n counts the real replies (rfq_vendors
                 replied); vendors that declined are named separately.

P2.5 (owner decisions 28 Nov): items that are not in the catalogue (P1.7 sourcing RTs) get an RFQ to the ONE vendor
procurement found (purpose sourcing, min 1), so GST %, payment terms and validity come through the quote flow; a
chosen quote that expired before the PO gets a fresh RFQ round (purpose fresh_quotes, app/supervisor/fresh_rfq.py).

Lock order: rfq row -> reminder row -> ticket row (as approval.py and sourcing.py). Nothing here commits.
Audit events and logs hold vendor codes and counts, never an email or an address.
"""
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.events.publisher import publish
from app.masterdata import settings_data as C
from app.models import Item, Reminder, Requisition, RequisitionLine, Rfq, RfqVendor, Ticket, Vendor, VendorItem
from app.settings import Settings, get_settings
from app.supervisor import approval as APPROVAL
from app.tools import mail as MAIL
from app.tools import ticket as T

log = logging.getLogger("p2p.rfq")

KINDS = ("rfq_vendor_reminder", "rfq_agent_check", "rfq_finalise_due")   # rfq_finalise_due: P2.3, 48 h
NO_QUOTE_EMAIL = "no_quote_email"
IST = timezone(timedelta(hours=5, minutes=30), "IST")   # times in emails are shown in Indian time
NO_CITY = "Delivery location: shared with the purchase order"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hour_length(settings: Settings) -> timedelta:
    """One P2P hour. TIME_SCALE=1440 makes it 2.5 seconds (24 hours = 1 minute)."""
    return timedelta(hours=1) / settings.time_scale


def shown(at: datetime) -> str:
    """'28 Nov 2026, 14:30 IST'."""
    return at.astimezone(IST).strftime("%d %b %Y, %H:%M IST")


def _vendor_text(vendor: Vendor) -> str:
    return f"{vendor.vendor_code} ({vendor.name})"


# ---------------------------------------------------------------- inputs
async def delivery_city(session: AsyncSession, req: Requisition) -> str | None:
    """The city of the company delivery address the request uses (owner decision 27 Nov: the address text is
    matched against Data admin > Company). A typed address or an address without a city -> None."""
    company = await C.get_value(session, C.COMPANY)
    for a in (company or {}).get("delivery_addresses") or []:
        if f"{a.get('label')}: {a.get('address')}" == req.delivery_location:
            return (a.get("city") or "").strip() or None
    return None


async def mapped_vendors(session: AsyncSession, item_id: uuid.UUID) -> list[Vendor]:
    """Active vendors with an active mapping to the item, in vendor code order."""
    rows = await session.scalars(
        select(Vendor).join(VendorItem, VendorItem.vendor_id == Vendor.id)
        .where(VendorItem.item_id == item_id, VendorItem.status == "active", Vendor.status == "active")
        .order_by(Vendor.vendor_code))
    return list(rows.all())


async def _agent(identity: IdentityClient, ticket: Ticket) -> dict | None:
    """The assigned finance agent as a Mail tool recipient, or None (unassigned, or no email in Identity).
    Identity down -> IdentityUnavailable (fail closed: nothing is saved)."""
    if ticket.assigned_agent_id is None:
        return None
    person = await identity.hierarchy(ticket.assigned_agent_id)
    ref = APPROVAL._ref(person)
    return ref if ref and ref.get("email") else None


@dataclass(frozen=True)
class OrderedItem:
    """What is bought when it is not a catalogue item (P1.7 sourcing): the requester's own item name. It has the
    same fields the RFQ, quote and finalise code read from a catalogue Item (P2.5)."""
    name: str
    unit: str = "each"
    item_code: str | None = None
    description: str | None = None
    id: uuid.UUID | None = None


async def ordered_item(session: AsyncSession, line: RequisitionLine) -> Item | OrderedItem:
    if line.item_id is not None:
        return await session.get(Item, line.item_id)
    return OrderedItem(name=line.item_name or "item")


def label(item: Item | OrderedItem) -> str:
    """'Laptop Dell 5440 (IT001)' or 'Ergonomic chair' (not in the catalogue)."""
    return f"{item.name} ({item.item_code})" if item.item_code else item.name


async def _line(session: AsyncSession, req: Requisition) -> tuple[RequisitionLine, Item | OrderedItem]:
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    return line, await ordered_item(session, line)


def _what(line: RequisitionLine, item: Item | OrderedItem) -> str:
    return f"{APPROVAL._qty(line.quantity)} {item.unit} {label(item)}"


# ---------------------------------------------------------------- emails (fixed templates)
def rfq_email(*, ticket: Ticket, vendor: Vendor, line: RequisitionLine, item: Item, req: Requisition,
              city: str | None, due_at: datetime, quote_hours: int) -> tuple[str, str]:
    """Subject and body of one vendor's RFQ. The subject carries the ticket number and the vendor code, so a
    reply can be linked to this RFQ (section 10, P2.2). Nothing about other vendors (section 12)."""
    ref = f"{ticket.ticket_number} / {vendor.vendor_code}"
    subject = f"RFQ {ref}: {_what(line, item)}"
    body = "\n".join([
        f"Dear {vendor.contact_person or f'{vendor.name} team'},", "",
        f"Please send us your latest quotation for the item below within {quote_hours} hours, by {shown(due_at)}.",
        "",
        f"RFQ reference: {ref} (please keep it in the subject of your reply)",
        f"Item: {label(item)}",
        *([f"Description: {item.description}"] if item.description else []),
        *([f"Specification: {line.specification}"] if line.specification else []),
        f"Quantity: {APPROVAL._qty(line.quantity)} {item.unit}",
        f"Needed by: {req.need_by.isoformat()}",
        f"Delivery city: {city}" if city else NO_CITY, "",
        "Please reply with:",
        "- Unit price (excluding GST)",
        "- GST %",
        "- Total amount (including GST)",
        "- Delivery time (days after the purchase order)",
        "- Quote validity (days)",
        "- Payment terms", "",
        "You may attach your quotation as a PDF. Please do not send bank details by email.",
    ])
    return subject, body


def reminder_email(*, ticket: Ticket, vendor: Vendor, line: RequisitionLine, item: Item, due_at: datetime,
                   hours_left: int) -> tuple[str, str]:
    ref = f"{ticket.ticket_number} / {vendor.vendor_code}"
    subject = f"Reminder: RFQ {ref}: quote due in {hours_left} hours"
    body = "\n".join([
        f"Dear {vendor.contact_person or f'{vendor.name} team'},", "",
        f"We have not received your quotation for RFQ {ref} ({_what(line, item)}) yet. It is due in {hours_left} "
        f"hours, by {shown(due_at)}.",
        "Please reply to the RFQ email with the unit price (excluding GST), GST %, total, delivery time, quote "
        "validity and payment terms.",
    ])
    return subject, body


# ---------------------------------------------------------------- send (stage 6 start)
async def latest_rfq(session: AsyncSession, ticket: Ticket, *, lock: bool = False) -> Rfq | None:
    query = select(Rfq).where(Rfq.ticket_id == ticket.id).order_by(Rfq.round.desc()).limit(1)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def _schedule(session: AsyncSession, rfq: Rfq, ticket: Ticket, kind: str, due_at: datetime) -> None:
    session.add(Reminder(kind=kind, ticket_id=ticket.id, rfq_id=rfq.id, seq=1, due_at=due_at))


async def send_rfqs(session: AsyncSession, identity: IdentityClient, ticket: Ticket, req: Requisition, *,
                    round_no: int = 1, now: datetime | None = None, settings: Settings | None = None,
                    vendors: list[Vendor] | None = None, purpose: str = "quotes",
                    min_quotes: int | None = None) -> Rfq:
    """The RFQ of this ticket and round; the same round again returns the saved one (rule 12).
    P2.5: vendors= the vendors to ask (default: the active vendors mapped to the catalogue item); purpose
    quotes | fresh_quotes (round 2+, the chosen quote expired) | sourcing (the one vendor procurement found,
    min_quotes 1, so no "fewer than 3" alert)."""
    existing = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id, Rfq.round == round_no))
    if existing is not None:
        return existing
    settings, now = settings or get_settings(), now or _now()
    line, item = await _line(session, req)
    if vendors is None:
        if item.id is None:
            raise ValueError("an RFQ without a catalogue item needs its vendors")
        vendors = await mapped_vendors(session, item.id)
    minimum = min_quotes or settings.min_quotes
    agent = await _agent(identity, ticket)
    city = await delivery_city(session, req)
    hour, quote_hours = hour_length(settings), settings.rfq_quote_hours
    due_at = now + quote_hours * hour
    asked = [v for v in vendors if v.quote_email]
    skipped = [v for v in vendors if not v.quote_email]

    rfq = Rfq(ticket_id=ticket.id, requisition_id=req.id, round=round_no, status="open", sent_at=now,
              due_at=due_at, vendors_mapped=len(vendors), vendors_asked=len(asked), min_quotes=minimum,
              purpose=purpose)
    session.add(rfq)
    await session.flush()
    for vendor in asked:          # one separate email per vendor (section 12)
        subject, body = rfq_email(ticket=ticket, vendor=vendor, line=line, item=item, req=req, city=city,
                                  due_at=due_at, quote_hours=quote_hours)
        message = await MAIL.send(session, kind="rfq", to=[], vendor=vendor, cc=[agent] if agent else [],
                                  subject=subject, body=body, ticket=ticket)
        session.add(RfqVendor(rfq_id=rfq.id, vendor_id=vendor.id, status="sent", message_id=message.message_id,
                              sent_at=now, due_at=due_at))
    for vendor in skipped:
        session.add(RfqVendor(rfq_id=rfq.id, vendor_id=vendor.id, status="not_sent", reason=NO_QUOTE_EMAIL))
    if asked:
        if settings.rfq_vendor_reminder_hours < quote_hours:
            await _schedule(session, rfq, ticket, "rfq_vendor_reminder", now + settings.rfq_vendor_reminder_hours * hour)
        await _schedule(session, rfq, ticket, "rfq_agent_check", due_at)
        await _schedule(session, rfq, ticket, "rfq_finalise_due", now + settings.rfq_finalise_hours * hour)   # P2.3

    below = len(asked) < minimum
    await T.add_note(session, ticket, "work", _work_note(asked, skipped, agent, below, due_at, minimum, ticket),
                     author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    if (below or skipped) and agent:
        await _alert_agent(session, ticket, line, item, asked, skipped, agent, minimum)
    publish(session, "p2p.rfq_sent", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id), round=round_no,
            purpose=purpose, item_code=item.item_code, vendor_codes=[v.vendor_code for v in asked],
            not_sent_vendor_codes=[v.vendor_code for v in skipped], vendors_mapped=len(vendors),
            vendors_asked=len(asked), min_quotes=minimum, below_minimum=below,
            agent_in_cc=agent is not None, due_at=due_at.isoformat())
    log.info("rfq_sent", extra={"ticket": ticket.ticket_number, "vendors_asked": len(asked),
                                "vendors_mapped": len(vendors), "below_minimum": below})
    await session.flush()
    return rfq


def _work_note(asked: list[Vendor], skipped: list[Vendor], agent: dict | None, below: bool, due_at: datetime,
               minimum: int, ticket: Ticket) -> str:
    if asked:
        parts = [f"RFQ sent to {len(asked)} vendor{'s' if len(asked) != 1 else ''} "
                 f"({', '.join(_vendor_text(v) for v in asked)}), each in a separate email"
                 + (", finance agent in CC" if agent else "") + f". Quotes are due by {shown(due_at)}."]
    else:
        parts = ["No RFQ could be sent: no active vendor with a quote email is mapped to this item."]
    if below:
        parts.append(f"Only {len(asked)} of the minimum {minimum} vendors were asked: add vendors in "
                     "Data admin > Vendors and Vendor-items, or go ahead with fewer quotes.")
    if skipped:
        parts.append("Not sent (no quote email in master data): "
                     f"{', '.join(_vendor_text(v) for v in skipped)}.")
    if agent is None:
        parts.append("No finance agent with an email is assigned, so nobody is in CC; please assign the ticket.")
    return " ".join(parts)


async def _alert_agent(session: AsyncSession, ticket: Ticket, line: RequisitionLine, item: Item | OrderedItem,
                       asked: list[Vendor], skipped: list[Vendor], agent: dict, minimum: int) -> None:
    """Section 6: fewer than 3 vendors mapped -> alert the agent; the agent goes ahead with fewer or adds vendors."""
    lines = [f"The RFQ for {ticket.ticket_number} ({_what(line, item)}) went to {len(asked)} vendor"
             f"{'s' if len(asked) != 1 else ''}; the minimum is {minimum}.", ""]
    lines.append("Asked: " + (", ".join(_vendor_text(v) for v in asked) if asked else "nobody"))
    if skipped:
        lines.append("Not sent, no quote email in master data: " + ", ".join(_vendor_text(v) for v in skipped))
    lines += ["", "Please add vendors and their item mapping in ProcureMate > Data admin, or go ahead with fewer "
                  "quotes. Your decision is noted on the ticket as a work note."]
    await MAIL.send(session, kind="rfq_agent_alert", to=[agent],
                    subject=f"RFQ {ticket.ticket_number}: only {len(asked)} of {minimum} vendors asked",
                    body="\n".join(lines), ticket=ticket)


# ---------------------------------------------------------------- timers (P2P worker)
async def _vendor_rows(session: AsyncSession, rfq: Rfq) -> list[tuple[RfqVendor, Vendor]]:
    rows = await session.execute(select(RfqVendor, Vendor).join(Vendor, Vendor.id == RfqVendor.vendor_id)
                                 .where(RfqVendor.rfq_id == rfq.id).order_by(Vendor.vendor_code))
    return list(rows.all())


async def run_one(session: AsyncSession, reminder_id: int, rfq_id: uuid.UUID | None, now: datetime,
                  settings: Settings, identity: IdentityClient | None = None) -> int:
    identity = identity or IdentityClient()
    rfq = None
    if rfq_id is not None:
        rfq = await session.scalar(select(Rfq).where(Rfq.id == rfq_id)
                                   .with_for_update().execution_options(populate_existing=True))
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id)
                                  .with_for_update().execution_options(populate_existing=True))
    if rfq is None or rfq.status != "open" or ticket.status in T.CLOSED:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0
    req = await session.get(Requisition, rfq.requisition_id)
    line, item = await _line(session, req)
    rows = await _vendor_rows(session, rfq)
    waiting = [(r, v) for r, v in rows if r.status == "sent"]
    agent = await _agent(identity, ticket)

    if reminder.kind == "rfq_vendor_reminder":
        hours_left = settings.rfq_quote_hours - settings.rfq_vendor_reminder_hours
        for r, vendor in waiting:
            subject, body = reminder_email(ticket=ticket, vendor=vendor, line=line, item=item, due_at=rfq.due_at,
                                           hours_left=hours_left)
            await MAIL.send(session, kind="rfq_reminder", to=[], vendor=vendor, cc=[agent] if agent else [],
                            subject=subject, body=body, ticket=ticket)
        publish(session, "p2p.rfq_vendor_reminder_sent", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
                vendor_codes=[v.vendor_code for _, v in waiting])
        log.info("rfq_vendor_reminder_sent", extra={"ticket": ticket.ticket_number, "vendors": len(waiting)})
    elif reminder.kind == "rfq_agent_check":
        if waiting:
            await _agent_check(session, ticket, rfq, rows, waiting, line, item, agent)
        else:
            log.info("rfq_all_quotes_in", extra={"ticket": ticket.ticket_number})
    elif reminder.kind == "rfq_finalise_due":     # P2.3: 48 hours -> the recommendation (stage 7)
        from app.supervisor import finalise as FIN   # finalise imports this module
        await FIN.on_48h(session, identity, rfq, ticket, now, settings)
    else:
        raise ValueError(f"unknown reminder kind {reminder.kind}")
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


async def _agent_check(session: AsyncSession, ticket: Ticket, rfq: Rfq, rows: list, waiting: list,
                       line: RequisitionLine, item: Item, agent: dict | None) -> None:
    """Section 4 stage 6 / section 7: after 24 hours, if any vendor has not replied, ask the agent."""
    asked = [(r, v) for r, v in rows if r.status != "not_sent"]
    arrived = [(r, v) for r, v in asked if r.status == "replied"]      # P2.2: real replies (quotes read or reading)
    declined = [(r, v) for r, v in asked if r.status == "declined"]
    got = f"{len(arrived)} of {len(asked)}"
    arrived_text = ", ".join(_vendor_text(v) for _, v in arrived) or "none yet"
    declined_text = ", ".join(_vendor_text(v) for _, v in declined)
    missing_text = ", ".join(_vendor_text(v) for _, v in waiting)
    await T.add_note(session, ticket, "work",
                     f"RFQ due time passed: these quotes arrived ({got}): {arrived_text}."
                     + (f" Declined: {declined_text}." if declined else "")
                     + f" No reply yet from {missing_text}. Finance agent: can we go ahead with the quotes received?",
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    if agent:
        await MAIL.send(session, kind="rfq_agent_check", to=[agent],
                        subject=f"RFQ {ticket.ticket_number}: {got} quotes arrived; go ahead?",
                        body="\n".join([
                            f"The quotes for {ticket.ticket_number} ({_what(line, item)}) were due at "
                            f"{shown(rfq.due_at)}.", "",
                            f"These quotes arrived ({got}): {arrived_text}",
                            *([f"Declined: {declined_text}"] if declined else []),
                            f"No reply yet: {missing_text}", "",
                            "Can we go ahead with the quotes received? Please answer with a work note on the "
                            "ticket in ProcureMate > P2P tickets."]),
                        ticket=ticket)
    publish(session, "p2p.rfq_agent_check_sent", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            received=len(arrived), asked=len(asked), declined=len(declined),
            missing_vendor_codes=[v.vendor_code for _, v in waiting],
            agent_emailed=agent is not None)
    log.info("rfq_agent_check_sent", extra={"ticket": ticket.ticket_number, "received": len(arrived),
                                            "asked": len(asked)})
