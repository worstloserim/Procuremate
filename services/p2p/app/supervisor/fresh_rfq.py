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
  stop()      C1 (owner decision 29 Nov, closes Q8): the assigned agent stops an open fresh RFQ with a reason, then
              either asks the old vendor to extend the expired quote (next=extend_quote) or closes the ticket
              (next=close). The fresh RFQ closes, its timers stop, vendors still "sent" become no_reply.
  extend()    after extend_quote: the agent types the vendor's new validity date (with a reason); the old selection
              gets that date and the PO is raised at once (every PO check again, the budget too).
Lock order: rfq -> selection -> ticket (as finalise.py). Nothing here commits.
"""
import logging
import uuid
from datetime import date, datetime, time, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import Item, Reminder, Requisition, RequisitionLine, Rfq, RfqVendor, Selection, Ticket, Vendor
from app.settings import Settings
from app.supervisor import rfq as RFQ
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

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


# ---------------------------------------------------------------- C1: the agent stops a fresh RFQ
NEXT_STEPS = ("extend_quote", "close")
MAX_REASON = 500
STOPPABLE = (None, "no_usable_quote", "recommended")     # the new round's selection, if any, is not decided yet


def _reason(reason: str | None) -> str:
    reason = " ".join((reason or "").split())
    if not reason or len(reason) > MAX_REASON:
        raise PurchaseError(422, "reason_required", f"Give a reason (at most {MAX_REASON} characters).")
    return reason


async def _locked_rfq(session: AsyncSession, ticket: Ticket, round_no: int) -> Rfq | None:
    return await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id, Rfq.round == round_no)
                                .with_for_update().execution_options(populate_existing=True))


async def _selection(session: AsyncSession, rfq: Rfq | None) -> Selection | None:
    if rfq is None:
        return None
    return await session.scalar(select(Selection).where(Selection.rfq_id == rfq.id).with_for_update()
                                .execution_options(populate_existing=True))


def extension_email(vendor: Vendor, ticket: Ticket, expired: str) -> str:
    return "\n".join([
        f"Dear {vendor.name},", "",
        f"Your quote for our request {ticket.ticket_number} expired on {expired}, before we could raise the "
        "purchase order.",
        "Please reply to this email if you can extend the quote at the same price, and give the date until which "
        "the quote is valid.", "", "Thank you,", "ProcureMate (on behalf of the finance team)"])


async def stop(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, reason: str,
               next_step: str, now: datetime) -> dict:
    """C1: stop the open fresh RFQ (assigned agent, reason), then extend_quote or close."""
    from app.supervisor import approval as APPROVAL
    from app.supervisor import finalise as FIN
    from app.tickets import views as V
    reason = _reason(reason)
    if next_step not in NEXT_STEPS:
        raise PurchaseError(422, "next_step_invalid", "Choose extend_quote or close.")
    ticket = await V.get_ticket(session, number)
    fresh = await RFQ.latest_rfq(session, ticket, lock=True)
    if fresh is None or fresh.purpose != "fresh_quotes" or fresh.status != "open":
        raise PurchaseError(409, "no_fresh_rfq", f"{number} has no open fresh RFQ to stop.")
    new_sel = await _selection(session, fresh)
    if (new_sel.status if new_sel else None) not in STOPPABLE:
        raise PurchaseError(409, "fresh_rfq_finalised", f"A fresh quote of {number} is already finalised.")
    old_rfq = await _locked_rfq(session, ticket, fresh.round - 1)
    old_sel = await _selection(session, old_rfq)
    ticket = await V.get_ticket(session, number, lock=True)
    FIN._assigned_only(ticket, agent_id)
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {number} is {ticket.status}.")
    if old_sel is None or old_sel.status != "superseded":
        raise PurchaseError(409, "no_expired_quote", f"{number} has no expired quote to go back to.")
    old_vendor = await session.get(Vendor, old_sel.vendor_id)
    if next_step == "extend_quote" and not old_vendor.quote_email:
        raise PurchaseError(409, "vendor_no_quote_email", f"{old_vendor.vendor_code} has no quote email to ask.")

    # 1. the fresh RFQ closes: no more reminders, vendors still waiting become no_reply, its selection closes
    fresh.status, fresh.closed_at = "closed", now
    if new_sel is not None:
        new_sel.status, new_sel.updated_at = "closed", now
    waiting = await session.execute(update(RfqVendor).where(RfqVendor.rfq_id == fresh.id, RfqVendor.status == "sent")
                                    .values(status="no_reply"))
    stopped = await session.execute(update(Reminder).where(Reminder.rfq_id == fresh.id, Reminder.status == "due")
                                    .values(status="cancelled", done_at=now))
    cancelled = stopped.rowcount or 0
    work = f"Fresh RFQ (round {fresh.round}) stopped by the finance agent. Reason: {reason}"

    if next_step == "extend_quote":
        # 2a. back to the expired quote: on hold until the agent enters the vendor's new validity date (extend())
        old_sel.status, old_sel.po_hold_reason, old_sel.updated_at = "po_on_hold", "quote_expired", now
        expired = RFQ.shown(old_sel.quote_expires_at) if old_sel.quote_expires_at else "before the purchase order"
        agent = await RFQ._agent(identity, ticket)
        await MAIL.send(session, kind="quote_extension_request", to=[], vendor=old_vendor,
                        cc=[agent] if agent else [], ticket=ticket,
                        subject=f"Quote extension {ticket.ticket_number} / {old_vendor.vendor_code}",
                        body=extension_email(old_vendor, ticket, expired))
        work += (f" {old_vendor.vendor_code} ({old_vendor.name}) is asked to extend the expired quote; enter the new "
                 "validity date with Extend quote to raise the purchase order.")
        await T.add_note(session, ticket, "work", work, author_id=str(agent_id), author_type="person")
    else:
        # 2b. the ticket closes: every timer stops; an FT without a PO is cancelled by set_status (P4.1 rule 4)
        old_sel.status, old_sel.updated_at = "closed", now
        await session.flush()
        cancelled += await APPROVAL.cancel_ticket_reminders(session, ticket, now)
        await T.add_note(session, ticket, "work", work + " The ticket is closed.", author_id=str(agent_id),
                         author_type="person")
        await T.set_status(session, ticket, "closed", by=str(agent_id), by_type="person",
                           reason="fresh RFQ stopped", on_behalf_of=ticket.requester_id)
        await T.add_note(session, ticket, "customer",
                         f"Your request {ticket.ticket_number} has been closed by the finance team. "
                         f"Reason: {F.mask_text(reason)}", author_id=str(agent_id), author_type="person",
                         on_behalf_of=ticket.requester_id)
    publish(session, "p2p.fresh_rfq_stopped", ticket_number=ticket.ticket_number, rfq_id=str(fresh.id),
            round=fresh.round, next=next_step, reason=F.mask_text(reason), by=str(agent_id),
            vendors_no_reply=waiting.rowcount or 0, cancelled_timers=cancelled,
            old_vendor_code=old_vendor.vendor_code)
    publish(session, "p2p.rfq_closed", ticket_number=ticket.ticket_number, rfq_id=str(fresh.id),
            cancelled_timers=cancelled, reason="fresh_rfq_stopped")
    log.info("fresh_rfq_stopped", extra={"ticket": ticket.ticket_number, "next": next_step})
    await session.flush()
    return {"ticket_number": ticket.ticket_number, "next": next_step, "ticket_status": ticket.status,
            "cancelled_timers": cancelled}


def end_of_day_ist(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=RFQ.IST) - timedelta(seconds=1)


async def extend(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str,
                 valid_until: date, reason: str, now: datetime, settings: Settings) -> dict:
    """C1: the vendor extended the expired quote (the agent read the reply): new validity date, then the PO."""
    from app.supervisor import finalise as FIN
    from app.supervisor import purchase_order as PO
    from app.tickets import views as V
    reason = _reason(reason)
    ticket = await V.get_ticket(session, number)
    latest = await RFQ.latest_rfq(session, ticket, lock=True)
    if latest is None or latest.purpose != "fresh_quotes" or latest.status != "closed" or latest.round < 2:
        raise PurchaseError(409, "no_extension_asked", f"{number} is not waiting for a quote extension.")
    old_rfq = await _locked_rfq(session, ticket, latest.round - 1)
    s = await _selection(session, old_rfq)
    ticket = await V.get_ticket(session, number, lock=True)
    FIN._assigned_only(ticket, agent_id)
    if s is None or s.status != "po_on_hold" or s.po_hold_reason != "quote_expired":
        raise PurchaseError(409, "no_extension_asked", f"{number} is not waiting for a quote extension.")
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {number} is {ticket.status}.")
    new_end = end_of_day_ist(valid_until)
    if new_end <= now:
        raise PurchaseError(422, "date_in_past", "The new validity date must be today or later.")
    old = s.quote_expires_at
    s.quote_expires_at, s.updated_at = new_end, now
    vendor = await session.get(Vendor, s.vendor_id)
    await T.add_note(session, ticket, "work",
                     f"Quote of {vendor.vendor_code} ({vendor.name}) extended until {RFQ.shown(new_end)} by the "
                     f"finance agent. Reason: {reason}", author_id=str(agent_id), author_type="person")
    publish(session, "p2p.quote_validity_extended", ticket_number=ticket.ticket_number, selection_id=str(s.id),
            vendor_code=vendor.vendor_code, old_expires_at=old.isoformat() if old else None,
            new_expires_at=new_end.isoformat(), reason=F.mask_text(reason), by=str(agent_id))
    req = await session.get(Requisition, old_rfq.requisition_id)
    outcome = await PO.raise_po(session, identity, s, ticket, req, now, settings, by=str(agent_id))
    po = await PO.get_po(session, ticket)
    return {"action": outcome, "ticket_number": ticket.ticket_number, "selection_status": s.status,
            "po_hold_reason": s.po_hold_reason, "po_number": po.po_number if po else None}


async def state(session: AsyncSession, ticket: Ticket) -> dict | None:
    """C1 (read only, finance agents): what the RFQ panel offers. can_stop: an open fresh RFQ whose quotes are not
    finalised yet. awaiting_extension: stopped with extend_quote; the agent enters the vendor's new date."""
    latest = await RFQ.latest_rfq(session, ticket)
    if latest is None or latest.purpose != "fresh_quotes" or ticket.status in T.CLOSED:
        return None
    new_sel = await session.scalar(select(Selection).where(Selection.rfq_id == latest.id))
    old_rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id, Rfq.round == latest.round - 1))
    old = await session.scalar(select(Selection).where(Selection.rfq_id == old_rfq.id)) if old_rfq else None
    return {"round": latest.round,
            "can_stop": latest.status == "open" and (new_sel.status if new_sel else None) in STOPPABLE
            and old is not None and old.status == "superseded",
            "awaiting_extension": latest.status == "closed" and old is not None and old.status == "po_on_hold"
            and old.po_hold_reason == "quote_expired"}
