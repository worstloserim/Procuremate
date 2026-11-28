"""Supervisor: fresh quotes when the chosen quote expired before the PO (docs/P2P_DESIGN.md section 6 "Quote expires
before PO"; Batch P2.5, owner decisions Q7, Q9 and Q13, 28 Nov). Plain rules, no AI.

  start()     called by purchase_order.raise_po() when the chosen quote has expired at PO time (same transaction),
              and by run_one() for tickets that were already on hold with quote_expired (p0011 inserted one
              fresh_rfq timer each). It:
                - marks the old selection superseded (kept; superseded_by is set when the new one is made);
                - sends RFQ round n+1 (purpose fresh_quotes) to the active mapped vendors, or, for a sourcing
                  ticket, to the same single vendor (Q9);
                - writes an agent work note and email, and the requester note "We are getting fresh prices...".
              The new quotes then go through the same recommend -> finalise -> budget -> 10% rule (against the
              APPROVED amount) -> PO. If every vendor declines, the usual all-declined close applies (Q13).
  "The agent can stop it" (section 6) is an open item (Q8).
Lock order: rfq -> selection -> ticket (as finalise.py). Nothing here commits.
"""
import logging
import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.events.publisher import publish
from app.models import Item, Reminder, Requisition, RequisitionLine, Rfq, Selection, Ticket, Vendor
from app.settings import Settings
from app.supervisor import rfq as RFQ
from app.tools import mail as MAIL
from app.tools import ticket as T

log = logging.getLogger("p2p.fresh_rfq")

KINDS = ("fresh_rfq",)


async def start(session: AsyncSession, identity: IdentityClient, s: Selection, ticket: Ticket, req: Requisition,
                now: datetime, settings: Settings, *, trigger: str, customer_note: bool = True) -> str:
    """Returns "fresh_rfq". The caller holds the rfq, selection and ticket locks."""
    old_vendor = await session.get(Vendor, s.vendor_id)
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    if req.source == "non_catalogue":                   # Q9: the same single vendor
        vendors, minimum = [old_vendor], 1
    else:
        item = await session.get(Item, line.item_id)
        vendors, minimum = await RFQ.mapped_vendors(session, item.id), None
    expired = s.quote_expires_at
    s.status, s.po_hold_reason, s.updated_at = "superseded", None, now
    stopped = await session.execute(update(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.status == "due",
                                                           Reminder.kind == "quote_validity")
                                    .values(status="cancelled", done_at=now))
    latest = await RFQ.latest_rfq(session, ticket)
    rfq = await RFQ.send_rfqs(session, identity, ticket, req, round_no=latest.round + 1, now=now, settings=settings,
                              vendors=vendors, purpose="fresh_quotes", min_quotes=minimum)
    when = RFQ.shown(expired) if expired else "before the purchase order"
    text = (f"The chosen quote from {old_vendor.vendor_code} ({old_vendor.name}) expired on {when} before the "
            f"purchase order, so fresh quotes were requested (RFQ round {rfq.round}, {rfq.vendors_asked} "
            f"vendor{'s' if rfq.vendors_asked != 1 else ''}). The new quotes go through the same finalise, budget "
            "and 10% rules against the approved amount.")
    await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    agent = await RFQ._agent(identity, ticket)
    if agent:
        await MAIL.send(session, kind="fresh_rfq_started", to=[agent],
                        subject=f"{ticket.ticket_number}: quote expired, fresh quotes requested", body=text,
                        ticket=ticket)
    if customer_note:
        await T.add_note(session, ticket, "customer",
                         f"We are getting fresh prices for {ticket.ticket_number}; you will get an update.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    publish(session, "p2p.fresh_rfq_started", ticket_number=ticket.ticket_number, old_selection_id=str(s.id),
            old_vendor_code=old_vendor.vendor_code, rfq_id=str(rfq.id), round=rfq.round,
            vendors_asked=rfq.vendors_asked, trigger=trigger, cancelled_timers=stopped.rowcount or 0)
    log.info("fresh_rfq_started", extra={"ticket": ticket.ticket_number, "round": rfq.round})
    await session.flush()
    return "fresh_rfq"


async def run_one(session: AsyncSession, reminder_id: int, rfq_id: uuid.UUID | None, now: datetime,
                  settings: Settings, identity: IdentityClient | None = None) -> int:
    """The p0011 timer for a ticket that was on hold with quote_expired before this batch (Q7)."""
    rfq = await session.scalar(select(Rfq).where(Rfq.id == rfq_id).with_for_update()
                               .execution_options(populate_existing=True)) if rfq_id else None
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    s = await session.scalar(select(Selection).where(Selection.rfq_id == rfq.id).with_for_update()
                             .execution_options(populate_existing=True)) if rfq else None
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id).with_for_update()
                                  .execution_options(populate_existing=True))
    if (s is None or s.status != "po_on_hold" or s.po_hold_reason != "quote_expired"
            or ticket.status in T.CLOSED):
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0
    req = await session.get(Requisition, rfq.requisition_id)
    await start(session, identity or IdentityClient(), s, ticket, req, now, settings, trigger="on_hold_before_p2_5")
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1
