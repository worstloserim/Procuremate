"""Supervisor, stage 7: finalise the quote (docs/P2P_DESIGN.md sections 4 stage 7, 6, 7, 10, 13, 14; Batch P2.3,
owner decisions 28 Nov). Plain rules, no AI: the AI never selects (section 10).

  recommend()        the bot compares the usable quotes (current, complete, still valid) with check.recommend() and
                     tells the assigned agent: "We received n quotes, this one is best; can I finalise it?" (one
                     email + work note, trace quote_recommended). When:
                       - every asked vendor has a complete quote or declined (maybe_recommend_early), or
                       - the agent's "Go ahead with fewer quotes" (go_ahead, from the 24 h check on), or
                       - 48 hours after the RFQ (rfq_finalise_due, hours / TIME_SCALE).
                     Vendors still "sent" become no_reply. Nothing usable -> the agent is told (section 6).
  finalise()         ONLY the assigned agent: the recommended quote, or another one with a reason. Refused: not
                     complete, superseded, past its validity. The RFQ closes (later replies are refused). Then
                     _advance(): budget (stage 3, excl. GST: short -> on hold) -> 10% rule (excl. GST: more ->
                     partner round 2 through approval.send_approval) -> ready for the PO, and P2.4 raises the
                     PO at once (purchase_order.raise_po, same transaction).
  budget_recheck()   the agent's "Check budget again" for a selection on hold.
  reapproved() / approval_closed()   approval.py calls these when round 2 is approved, rejected or expires.
  run_one()          quote_validity: the chosen quote expires before the PO -> agent email + work note (Q3).

The requester gets customer notes without vendor names or prices (section 12).
Lock order: rfq -> reminder -> rfq_vendor -> quote -> ticket (as rfq.py and quotes.py). Nothing here commits.
"""
import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import (EmailMessage, PartnerApproval, Project, Quote, QuoteField, Reminder, Requisition,
                        RequisitionLine, Rfq, RfqVendor, Selection, Ticket, Vendor)
from app.settings import Settings, get_settings
from app.supervisor import approval as APPROVAL
from app.supervisor import rfq as RFQ
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.finalise")

KINDS = ("quote_validity",)            # rfq_finalise_due is an RFQ timer (rfq.KINDS)
OPEN_RFQ_TIMERS = ("rfq_vendor_reminder", "rfq_agent_check", "rfq_finalise_due")
WAITING_FOR_PO = ("on_hold_budget", "awaiting_reapproval", "ready_for_po", "po_on_hold")
MAX_REASON = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _vendor_text(code: str, name: str) -> str:
    return f"{code} ({name})"


# ---------------------------------------------------------------- inputs
async def _context(session: AsyncSession, rfq: Rfq):
    req = await session.get(Requisition, rfq.requisition_id)
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    item = await RFQ.ordered_item(session, line)       # P2.5: also an item that is not in the catalogue
    return req, line, item


def _links(ticket: Ticket, vendor_code: str, item, project: Project) -> list[tuple[str, str]]:
    """Trace links; an item that is not in the catalogue has no item code to link."""
    return ([("ticket", ticket.ticket_number), ("vendor", vendor_code)]
            + ([("item", item.item_code)] if item.item_code else []) + [("project", project.project_code)])


def expires_at(received_at: datetime, validity_days: int, settings: Settings) -> datetime:
    """Validity counts from the reply, in P2P days (1 day / TIME_SCALE, like every P2P timer; owner decision Q3)."""
    return received_at + validity_days * APPROVAL.day_length(settings)


async def candidates(session: AsyncSession, rfq: Rfq, line: RequisitionLine, now: datetime,
                     settings: Settings) -> tuple[list[dict], dict]:
    """(usable quotes as check.recommend() candidates, counts). Usable = current, complete, not expired."""
    rows = (await session.execute(
        select(RfqVendor, Vendor, Quote, EmailMessage)
        .join(Vendor, Vendor.id == RfqVendor.vendor_id)
        .outerjoin(Quote, (Quote.rfq_vendor_id == RfqVendor.id) & Quote.is_current.is_(True))
        .outerjoin(EmailMessage, EmailMessage.id == Quote.email_id)
        .where(RfqVendor.rfq_id == rfq.id).order_by(Vendor.vendor_code))).all()
    usable, counts = [], {"asked": 0, "declined": 0, "no_reply": 0, "not_complete": 0, "expired": 0}
    for row, vendor, quote, email in rows:
        if row.status == "not_sent":
            continue
        counts["asked"] += 1
        if row.status == "declined":
            counts["declined"] += 1
            continue
        if quote is None:
            counts["no_reply"] += 1
            continue
        if quote.status != "complete":
            counts["not_complete"] += 1
            continue
        values = {f.field: f.value for f in (await session.scalars(
            select(QuoteField).where(QuoteField.quote_id == quote.id))).all()}
        validity = int(values["validity_days"])
        until = expires_at(email.created_at, validity, settings)
        if until <= now:
            counts["expired"] += 1
            continue
        unit = Decimal(values["unit_price"])
        usable.append({"quote_id": str(quote.id), "vendor_code": vendor.vendor_code, "vendor_name": vendor.name,
                       "unit_price": values["unit_price"],
                       "amount_excl_gst": CHECK.plain(CHECK._money(unit * line.quantity)),
                       "total_incl_gst": values["total"], "gst_percent": values["gst_percent"],
                       "delivery_days": int(values["delivery_days"]), "validity_days": validity,
                       "payment_terms": values["payment_terms"], "expires_at": until.isoformat()})
    return usable, counts


async def all_answered(session: AsyncSession, rfq: Rfq) -> bool:
    """Q2: every asked vendor has a complete current quote or declined (none waiting, being read or incomplete)."""
    rows = (await session.execute(
        select(RfqVendor, Quote).outerjoin(Quote, (Quote.rfq_vendor_id == RfqVendor.id) & Quote.is_current.is_(True))
        .where(RfqVendor.rfq_id == rfq.id, RfqVendor.status != "not_sent"))).all()
    return bool(rows) and all(r.status == "declined" or (q is not None and q.status == "complete") for r, q in rows)


async def get_selection(session: AsyncSession, rfq: Rfq, *, lock: bool = False) -> Selection | None:
    query = select(Selection).where(Selection.rfq_id == rfq.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def _lock_rfq(session: AsyncSession, ticket: Ticket) -> Rfq:
    rfq = await RFQ.latest_rfq(session, ticket, lock=True)
    if rfq is None:
        raise PurchaseError(404, "no_rfq", f"{ticket.ticket_number} has no RFQ.")
    return rfq


def _assigned_only(ticket: Ticket, agent_id: uuid.UUID) -> None:
    """Owner decision 28 Nov: only the assigned finance agent decides stage 7 (others reassign first)."""
    if ticket.assigned_agent_id != agent_id:
        raise PurchaseError(403, "not_assigned_agent", f"Only the finance agent assigned to {ticket.ticket_number} "
                                                       "can do this. Reassign the ticket first.")


# ---------------------------------------------------------------- recommend
def _table(rows: list[dict], pick: dict | None) -> list[str]:
    lines = ["Vendor | Amount excl. GST | Total incl. GST | Delivery | Validity | Payment terms"]
    for c in rows:
        mark = "  <- recommended" if pick and c["quote_id"] == pick["quote_id"] else ""
        lines.append(f"{_vendor_text(c['vendor_code'], c['vendor_name'])} | {CHECK.inr(Decimal(c['amount_excl_gst']))}"
                     f" | {CHECK.inr(Decimal(c['total_incl_gst']))} | {c['delivery_days']} days | "
                     f"{c['validity_days']} days | {c['payment_terms']}{mark}")
    return lines


async def recommend(session: AsyncSession, identity: IdentityClient, rfq: Rfq, ticket: Ticket, *, trigger: str,
                    now: datetime, settings: Settings) -> Selection:
    """The caller holds the rfq lock. One recommendation per RFQ; after "no usable quote" it may run again."""
    selection = await get_selection(session, rfq, lock=True)
    if selection is not None and selection.status != "no_usable_quote":
        return selection
    req, line, item = await _context(session, rfq)
    project = await session.get(Project, req.project_id)

    if trigger in ("go_ahead", "timer_48h"):            # vendors still waiting get no further say
        waiting = (await session.execute(select(RfqVendor, Vendor).join(Vendor, Vendor.id == RfqVendor.vendor_id)
                                         .where(RfqVendor.rfq_id == rfq.id, RfqVendor.status == "sent")
                                         .with_for_update(of=RfqVendor))).all()
        for row, _ in waiting:
            row.status = "no_reply"
        if waiting:
            publish(session, "p2p.vendor_no_reply", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
                    vendor_codes=[v.vendor_code for _, v in waiting], trigger=trigger)

    usable, counts = await candidates(session, rfq, line, now, settings)
    result = CHECK.recommend(usable, need_by=req.need_by, today=now.date())
    if selection is None:
        selection = Selection(rfq_id=rfq.id, ticket_id=ticket.id, status="no_usable_quote", trigger=trigger)
        session.add(selection)
        await session.flush()
        await _link_superseded(session, ticket, selection)       # P2.5: a fresh RFQ round replaces the old choice
    selection.trigger, selection.inputs, selection.updated_at = trigger, usable, now
    agent = await RFQ._agent(identity, ticket)
    what = RFQ._what(line, item)
    summary = (f"{len(usable)} usable quote{'s' if len(usable) != 1 else ''} of {counts['asked']} vendors asked"
               f" ({counts['declined']} declined, {counts['no_reply']} no reply, {counts['not_complete']} not "
               f"complete, {counts['expired']} expired)")

    if result.pick is None:
        selection.status = "no_usable_quote"
        reason = "all_declined" if counts["asked"] and counts["declined"] == counts["asked"] else "none_usable"
        if (rfq.purpose == "sourcing" and counts["asked"] and not counts["not_complete"] and not counts["expired"]):
            # P2.5 (owner decision Q14): the vendor procurement found declined or did not quote -> back to them
            await _sourcing_back(session, identity, rfq, ticket, selection, now)
            return selection
        if reason == "all_declined":
            await _close_all_declined(session, rfq, ticket, selection, agent, counts, trigger, now)
            return selection
        text = (f"No usable quote for {ticket.ticket_number} ({what}): {summary}. Please complete a quote on the "
                "ticket (correct the fields, Mark complete) and press Go ahead, or add vendors in Data admin.")
        await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        if agent:
            await MAIL.send(session, kind="rfq_no_usable_quote", to=[agent],
                            subject=f"RFQ {ticket.ticket_number}: no usable quote", body=text, ticket=ticket)
        publish(session, "p2p.no_usable_quote", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
                trigger=trigger, reason=reason, **counts)
        log.info("quote_no_usable", extra={"ticket": ticket.ticket_number, "reason": reason})
        await session.flush()
        return selection

    pick = result.pick
    trace = await record_trace(
        session, kind="quote_recommended", trigger=trigger,
        context={"ticket": ticket.ticket_number, "need_by": req.need_by.isoformat(), "today": now.date().isoformat(),
                 "quantity": CHECK.plain(line.quantity.normalize()), "candidates": usable, **counts},
        proposal={"rule": result.rule, "quote_id": pick["quote_id"], "vendor_code": pick["vendor_code"],
                  "amount_excl_gst": pick["amount_excl_gst"], "meets_need_by": result.meets_need_by},
        resolution={"status": "recommended", "waiting_for": "assigned finance agent"},
        decided_by=T.BOT, decided_by_type="bot",
        links=_links(ticket, pick["vendor_code"], item, project))
    selection.status, selection.recommended_quote_id = "recommended", uuid.UUID(pick["quote_id"])
    selection.rule, selection.meets_need_by, selection.recommended_at = result.rule, result.meets_need_by, now
    selection.recommend_trace_id = trace.id

    below = len(usable) < rfq.min_quotes
    lines = [f"We received {len(usable)} usable quote{'s' if len(usable) != 1 else ''} for {ticket.ticket_number} "
             f"({what}); this one is best: {_vendor_text(pick['vendor_code'], pick['vendor_name'])}. "
             "Can I finalise it?", "", f"Reason: {result.rule}", "", *_table(result.ranked, pick), "",
             summary + "."]
    if below:
        lines.append(f"This is below the minimum of {rfq.min_quotes} quotes: go ahead with fewer, or add vendors.")
    if result.meets_need_by is False:
        lines.append(f"No quote can deliver by the need-by date {req.need_by.isoformat()}.")
    lines += ["", "Finalise it, or pick another quote with a reason, in ProcureMate > P2P tickets > RFQ."]
    await T.add_note(session, ticket, "work", " ".join(x for x in lines if x and "|" not in x),
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    if agent:
        await MAIL.send(session, kind="rfq_recommendation", to=[agent],
                        subject=f"RFQ {ticket.ticket_number}: {len(usable)} quotes received; can I finalise "
                                f"{pick['vendor_code']}?", body="\n".join(lines), ticket=ticket)
    publish(session, "p2p.quote_recommended", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            trigger=trigger, quote_id=pick["quote_id"], vendor_code=pick["vendor_code"],
            amount_excl_gst=pick["amount_excl_gst"], meets_need_by=result.meets_need_by, usable=len(usable),
            below_minimum=below, trace_id=str(trace.id), **counts)
    log.info("quote_recommended", extra={"ticket": ticket.ticket_number, "trigger": trigger, "usable": len(usable)})
    await session.flush()
    return selection


async def _close_all_declined(session: AsyncSession, rfq: Rfq, ticket: Ticket, selection: Selection,
                              agent: dict | None, counts: dict, trigger: str, now: datetime) -> None:
    """P2.3a (owner decision 28 Nov): every asked vendor declined (none waiting, incomplete or to review) -> the
    ticket closes in the same transaction. The requester's note names no vendor; the agent gets an FYI email
    instead of the "no usable quote" one; every due timer of the ticket stops. (Later: send it to procurement.)
    P2.4 (p0010): the selection is closed too (closed no longer needs a chosen quote), with p2p.selection_closed."""
    n = counts["asked"]
    selection.status, rfq.status, rfq.closed_at = "closed", "closed", now
    await session.flush()
    cancelled = await APPROVAL.cancel_ticket_reminders(session, ticket, now)
    await T.set_status(session, ticket, "closed", by=T.BOT, by_type="bot", reason="all vendors declined",
                       on_behalf_of=ticket.requester_id)
    work = f"All {n} vendors declined; the ticket is closed."
    await T.add_note(session, ticket, "work", work, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    await T.add_note(session, ticket, "customer",
                     f"Vendors could not supply the item for your request {ticket.ticket_number}, so the request is "
                     "closed. You can raise a new request for a different item, or ask finance support for help.",
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    if agent:
        await MAIL.send(session, kind="rfq_all_declined", to=[agent],
                        subject=f"RFQ {ticket.ticket_number}: all vendors declined; ticket closed",
                        body=f"For your information: {work} The requester is told and can raise a new request.",
                        ticket=ticket)
    publish(session, "p2p.no_usable_quote", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            trigger=trigger, reason="all_declined", ticket_closed=True, **counts)
    publish(session, "p2p.rfq_closed", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            cancelled_timers=cancelled, reason="all_declined")
    publish(session, "p2p.selection_closed", ticket_number=ticket.ticket_number, approval_id=None,
            reason="all_declined", cancelled_timers=cancelled)
    log.info("quote_all_declined", extra={"ticket": ticket.ticket_number, "vendors": n})
    await session.flush()


async def _sourcing_back(session: AsyncSession, identity: IdentityClient, rfq: Rfq, ticket: Ticket,
                         selection: Selection, now: datetime) -> None:
    from app.supervisor import sourcing as SOURCING    # sourcing imports approval, which imports this module
    rows = (await session.execute(select(RfqVendor, Vendor).join(Vendor, Vendor.id == RfqVendor.vendor_id)
                                  .where(RfqVendor.rfq_id == rfq.id, RfqVendor.status != "not_sent"))).all()
    declined = [v for r, v in rows if r.status == "declined"]
    no_reply = [v for r, v in rows if r.status in ("no_reply", "sent")]
    await SOURCING.back_to_procurement(session, identity, rfq, ticket, selection, declined=declined,
                                       no_reply=no_reply, now=now, settings=get_settings())
    publish(session, "p2p.selection_closed", ticket_number=ticket.ticket_number, approval_id=None,
            reason="back_to_procurement", cancelled_timers=0)
    await session.flush()


async def _link_superseded(session: AsyncSession, ticket: Ticket, new: Selection) -> None:
    """The choice a fresh RFQ replaced (status superseded, kept) points to the new selection."""
    old = (await session.scalars(select(Selection).where(Selection.ticket_id == ticket.id,
                                                         Selection.status == "superseded",
                                                         Selection.superseded_by.is_(None),
                                                         Selection.id != new.id))).all()
    for s in old:
        s.superseded_by = new.id
        publish(session, "p2p.selection_superseded", ticket_number=ticket.ticket_number, selection_id=str(s.id),
                superseded_by=str(new.id))


async def maybe_recommend_early(session: AsyncSession, identity: IdentityClient | None, rfq: Rfq, ticket: Ticket,
                                now: datetime, settings: Settings | None = None) -> Selection | None:
    """Q2: called after a reply is read, a quote marked complete or a vendor declined. The caller holds the rfq
    lock. Identity down -> the recommendation waits for the 48 h timer (nothing breaks)."""
    from app.clients.identity import IdentityUnavailable
    settings = settings or get_settings()
    if rfq.status != "open" or ticket.status in T.CLOSED:
        return None
    selection = await get_selection(session, rfq)
    if selection is not None and selection.status != "no_usable_quote":
        return None
    if not await all_answered(session, rfq):
        return None
    try:
        async with session.begin_nested():
            return await recommend(session, identity or IdentityClient(), rfq, ticket, trigger="all_answered",
                                   now=now, settings=settings)
    except IdentityUnavailable:
        log.warning("recommend_waits_identity_down", extra={"ticket": ticket.ticket_number})
        return None


async def go_ahead(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, *,
                   now: datetime | None = None, settings: Settings | None = None) -> dict:
    """"Go ahead with fewer quotes" (closes the P2.1 open item): from the 24 h check on."""
    settings, now = settings or get_settings(), now or _now()
    ticket = await V.get_ticket(session, number)
    rfq = await _lock_rfq(session, ticket)
    ticket = await V.get_ticket(session, number, lock=True)
    _assigned_only(ticket, agent_id)
    if rfq.status != "open" or ticket.status in T.CLOSED:
        raise PurchaseError(409, "rfq_closed", f"The RFQ of {ticket.ticket_number} is closed.")
    if now < rfq.due_at:
        raise PurchaseError(409, "too_early", "Going ahead with fewer quotes is possible after the 24-hour check "
                                              f"({RFQ.shown(rfq.due_at)}).")
    selection = await get_selection(session, rfq)
    if selection is not None and selection.status != "no_usable_quote":
        raise PurchaseError(409, "already_recommended", "A recommendation is already there; finalise it or pick "
                                                        "another quote.")
    publish(session, "p2p.rfq_go_ahead", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id), by=str(agent_id))
    selection = await recommend(session, identity, rfq, ticket, trigger="go_ahead", now=now, settings=settings)
    return {"ticket_number": ticket.ticket_number, "selection_status": selection.status}


async def on_48h(session: AsyncSession, identity: IdentityClient, rfq: Rfq, ticket: Ticket, now: datetime,
                 settings: Settings) -> None:
    """rfq.run_one, kind rfq_finalise_due (the caller holds rfq, reminder and ticket locks)."""
    selection = await get_selection(session, rfq)
    if selection is not None:
        # recommended earlier, or "no usable quote" was already told (P2.3a, 7b): no second email. The agent goes
        # on with Go ahead, or a Mark complete brings the early recommendation.
        log.info("rfq_48h_skipped", extra={"ticket": ticket.ticket_number, "selection_status": selection.status})
        return
    await recommend(session, identity, rfq, ticket, trigger="timer_48h", now=now, settings=settings)


# ---------------------------------------------------------------- finalise (agent)
async def finalise(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str,
                   quote_id: uuid.UUID, reason: str | None, *, now: datetime | None = None,
                   settings: Settings | None = None) -> dict:
    settings, now = settings or get_settings(), now or _now()
    reason = " ".join((reason or "").split()) or None
    if reason and len(reason) > MAX_REASON:
        raise PurchaseError(422, "reason_too_long", f"At most {MAX_REASON} characters.")
    ticket = await V.get_ticket(session, number)
    rfq = await _lock_rfq(session, ticket)
    selection = await get_selection(session, rfq, lock=True)
    ticket = await V.get_ticket(session, number, lock=True)
    _assigned_only(ticket, agent_id)
    if selection is not None and selection.chosen_quote_id is not None:
        if selection.chosen_quote_id == quote_id:
            return {"action": "unchanged", **_result(ticket, selection)}
        raise PurchaseError(409, "already_finalised", f"{ticket.ticket_number} is already finalised.")
    if ticket.status in T.CLOSED or rfq.status != "open":
        raise PurchaseError(409, "rfq_closed", f"The RFQ of {ticket.ticket_number} is closed.")
    if selection is None or selection.status != "recommended":
        raise PurchaseError(409, "not_recommended", "There is no recommendation yet (it comes when every vendor has "
                                                    "answered, after 48 hours, or with Go ahead).")
    req, line, item = await _context(session, rfq)
    found = (await session.execute(select(Quote, RfqVendor, Vendor, EmailMessage)
                                   .join(RfqVendor, RfqVendor.id == Quote.rfq_vendor_id)
                                   .join(Vendor, Vendor.id == RfqVendor.vendor_id)
                                   .join(EmailMessage, EmailMessage.id == Quote.email_id)
                                   .where(Quote.id == quote_id, RfqVendor.rfq_id == rfq.id))).first()
    if found is None:
        raise PurchaseError(404, "quote_not_found", "This quote does not belong to the RFQ.")
    quote, row, vendor, email = found
    if not quote.is_current:
        raise PurchaseError(409, "quote_superseded", "A later reply from this vendor replaced this quote.")
    if quote.status != "complete":
        raise PurchaseError(409, "quote_not_complete", "Only a complete quote can be finalised (correct the fields "
                                                       "and Mark complete first).")
    values = {f.field: f.value for f in (await session.scalars(select(QuoteField)
                                                               .where(QuoteField.quote_id == quote.id))).all()}
    until = expires_at(email.created_at, int(values["validity_days"]), settings)
    if until <= now:
        raise PurchaseError(409, "quote_expired", f"This quote expired on {RFQ.shown(until)}.")
    recommended = quote.id == selection.recommended_quote_id
    if not recommended and not reason:
        raise PurchaseError(422, "reason_required", "Give a reason for not taking the recommended quote.")

    rec_quote = await session.get(Quote, selection.recommended_quote_id)
    rec_vendor = await session.get(Vendor, (await session.get(RfqVendor, rec_quote.rfq_vendor_id)).vendor_id)
    project = await session.get(Project, req.project_id)
    amount = CHECK._money(Decimal(values["unit_price"]) * line.quantity)
    trace = await record_trace(
        session, kind="quote_finalised", trigger="agent",
        context={"ticket": ticket.ticket_number, "rule": selection.rule, "candidates": len(selection.inputs or [])},
        proposal={"quote_id": str(rec_quote.id), "vendor_code": rec_vendor.vendor_code},
        resolution={"quote_id": str(quote.id), "vendor_code": vendor.vendor_code,
                    "amount_excl_gst": CHECK.plain(amount), "total_incl_gst": values["total"],
                    "followed_recommendation": recommended, "reason": F.mask_text(reason)},
        decided_by=str(agent_id), decided_by_type="person",
        links=_links(ticket, vendor.vendor_code, item, project))
    selection.chosen_quote_id, selection.vendor_id = quote.id, vendor.id
    selection.amount_excl_gst, selection.amount_incl_gst = amount, Decimal(values["total"])
    selection.chosen_by, selection.chosen_at, selection.reason = str(agent_id), now, reason
    selection.finalise_trace_id, selection.quote_expires_at, selection.updated_at = trace.id, until, now

    # the RFQ closes: later replies are refused (quotes.receive_reply), its timers stop
    rfq.status, rfq.closed_at = "closed", now
    cancelled = await session.execute(update(Reminder).where(Reminder.rfq_id == rfq.id, Reminder.status == "due",
                                                             Reminder.kind.in_(OPEN_RFQ_TIMERS))
                                      .values(status="cancelled", done_at=now))
    session.add(Reminder(kind="quote_validity", ticket_id=ticket.id, rfq_id=rfq.id, seq=1, due_at=until))
    publish(session, "p2p.rfq_closed", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            cancelled_timers=cancelled.rowcount or 0)
    await T.add_note(session, ticket, "work",
                     f"Quote from {_vendor_text(vendor.vendor_code, vendor.name)} finalised by the finance agent: "
                     f"{CHECK.inr(amount)} excl. GST ({CHECK.inr(Decimal(values['total']))} incl. GST)."
                     + ("" if recommended else f" Not the recommended quote ({rec_vendor.vendor_code}). Reason: "
                                               f"{APPROVAL.sentence(reason)}")
                     + " The RFQ is closed.", author_id=str(agent_id), author_type="person")
    publish(session, "p2p.quote_finalised", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            quote_id=str(quote.id), vendor_code=vendor.vendor_code, amount_excl_gst=CHECK.plain(amount),
            total_incl_gst=values["total"], followed_recommendation=recommended,
            recommended_vendor_code=rec_vendor.vendor_code, reason=F.mask_text(reason), by=str(agent_id),
            trace_id=str(trace.id))
    log.info("quote_finalised", extra={"ticket": ticket.ticket_number, "followed": recommended})
    outcome = await _advance(session, identity, selection, ticket, req, project, now, settings)
    await session.flush()
    return {"action": outcome, **_result(ticket, selection)}


def shown_increase_pct(s: Selection) -> Decimal | None:
    """The increase % as every view and email shows it (P3.1 fix 4, owner rule P2.3a): when round 2 was needed, it
    rounds UP (10.00125 -> 10.01). Worked out from the stored amounts, so selections saved before P2.3a (stored
    10.00 although they went to round 2, e.g. RT0002535) show the same as new ones; the stored row is not changed."""
    if s.increase_pct is None or s.amount_excl_gst is None or not s.approved_amount:
        return s.increase_pct
    round2 = s.reapproval_id is not None or CHECK.needs_reapproval(s.amount_excl_gst, s.approved_amount,
                                                                   get_settings().reapproval_pct)
    return CHECK.increase_pct(s.amount_excl_gst, s.approved_amount, round_up=round2)


def _result(ticket: Ticket, s: Selection) -> dict:
    shown = shown_increase_pct(s)
    return {"ticket_number": ticket.ticket_number, "ticket_status": ticket.status, "selection_status": s.status,
            "amount_excl_gst": str(s.amount_excl_gst) if s.amount_excl_gst is not None else None,
            "increase_pct": str(shown) if shown is not None else None}


async def _approved(session: AsyncSession, ticket: Ticket) -> PartnerApproval:
    return await session.scalar(select(PartnerApproval).where(PartnerApproval.ticket_id == ticket.id,
                                                              PartnerApproval.status == "approved")
                                .order_by(PartnerApproval.round.desc()).limit(1))


async def _advance(session: AsyncSession, identity: IdentityClient, s: Selection, ticket: Ticket, req: Requisition,
                   project: Project, now: datetime, settings: Settings) -> str:
    """Stage 3 again (budget, excl. GST: A3), then the 10% rule, then ready for the PO.
    P2.3a: the approved amount and the increase are set first, so a selection on hold shows them too."""
    approved = await _approved(session, ticket)
    if approved is None and req.source == "non_catalogue":
        # P2.5 option A (owner decision Q1): a sourcing quote is finalised BEFORE any approval: the requester
        # confirms the quoted cost (budget and owner checked there), then the partner approves it, then the PO.
        from app.supervisor import sourcing as SOURCING
        return await SOURCING.quote_ready(session, s, ticket, req, now, settings)
    needs = CHECK.needs_reapproval(s.amount_excl_gst, approved.amount, settings.reapproval_pct)   # exact values
    s.approved_amount = approved.amount
    s.increase_pct = CHECK.increase_pct(s.amount_excl_gst, approved.amount, round_up=needs)
    budget = await CHECK.check_budget(session, project, s.amount_excl_gst)
    if not budget.ok:
        return await hold_for_budget(session, s, ticket, req, project, budget)

    if needs:
        details = await reapproval_lines(session, s)
        approval = await APPROVAL.send_approval(session, identity, ticket, req, amount=s.amount_excl_gst,
                                                amount_basis="final_quote", round_no=approved.round + 1, now=now,
                                                settings=settings, extra_lines=details)
        s.status, s.reapproval_id = "awaiting_reapproval", approval.id
        await T.add_note(session, ticket, "customer",
                         f"The final price for your request {ticket.ticket_number} is more than the approved estimate, "
                         "so the partner who owns the project must approve it again. You will get an update.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
        publish(session, "p2p.reapproval_needed", ticket_number=ticket.ticket_number, approval_id=str(approval.id),
                round=approval.round, approved_amount=str(approved.amount), amount=str(s.amount_excl_gst),
                increase_pct=str(s.increase_pct), limit_pct=str(settings.reapproval_pct))
        log.info("reapproval_needed", extra={"ticket": ticket.ticket_number})
        return "awaiting_reapproval"
    return await _ready(session, identity, s, ticket, req, now, settings, by_reapproval=False)


async def hold_for_budget(session: AsyncSession, s: Selection, ticket: Ticket, req: Requisition, project: Project,
                          budget: CHECK.BudgetResult) -> str:
    """Stage 3 again: the budget is short for the final amount (at finalise or, P2.4, when the PO is raised).
    The agent presses "Check budget again" once funds are arranged; the requester is told once, without figures."""
    first = s.status != "on_hold_budget"
    s.status = "on_hold_budget"
    await T.add_note(session, ticket, "work",
                     f"Budget short for the final amount: project {project.project_code} has "
                     f"{CHECK.inr(budget.available)} available, the quote needs {CHECK.inr(s.amount_excl_gst)} "
                     f"(short by {CHECK.inr(budget.shortfall)}). The partner is told; press Check budget again "
                     "once funds are arranged.", author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    if first:
        await T.add_note(session, ticket, "customer",
                         f"Your request {ticket.ticket_number} is on hold until the project budget is arranged. "
                         "Finance support is on it; you will get an update.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    publish(session, "p2p.final_budget_short", ticket_number=ticket.ticket_number, project_code=project.project_code,
            partner_id=str(req.partner_id), amount=str(s.amount_excl_gst), available=str(budget.available),
            shortfall=str(budget.shortfall), first=first)
    log.info("purchase_refused", extra={"reason": "budget_short"})
    return "on_hold_budget"


async def _ready(session: AsyncSession, identity: IdentityClient, s: Selection, ticket: Ticket, req: Requisition,
                 now: datetime, settings: Settings, *, by_reapproval: bool) -> str:
    """Ready for the PO, and (P2.4) the PO is raised at once in the same transaction. Returns po_raised,
    po_on_hold or on_hold_budget. The requester gets the PO note; only when the PO waits for a person do they get
    "a vendor is selected" (after round 2 the approval's own customer note says that)."""
    from app.supervisor import purchase_order as PO    # purchase_order imports this module

    s.status, s.updated_at = "ready_for_po", now
    publish(session, "p2p.ready_for_po", ticket_number=ticket.ticket_number, amount_excl_gst=str(s.amount_excl_gst),
            increase_pct=str(s.increase_pct), by_reapproval=by_reapproval)
    log.info("ready_for_po", extra={"ticket": ticket.ticket_number})
    # after round 2 the approval's own customer note carries the PO line (approval._next_step), so one note
    outcome = await PO.raise_po(session, identity, s, ticket, req, now, settings, customer_note=not by_reapproval)
    if outcome == "po_on_hold" and not by_reapproval:
        await T.add_note(session, ticket, "customer",
                         f"A vendor is selected for your request {ticket.ticket_number} and the order is being "
                         "placed. You will get an update.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    return outcome


async def reapproval_lines(session: AsyncSession, s: Selection) -> list[str]:
    """Q4: what the partner sees in round 2 (email and Approvals tab). Partners may see vendor and prices."""
    view = await round2_view(session, s)
    lines = ["This is a second approval: the final quote is more than "
             f"{CHECK.plain(get_settings().reapproval_pct.normalize())}% above the amount approved before.",
             f"Approved before: {CHECK.inr(Decimal(view['approved_amount']))} excl. GST",
             f"Final quote: {CHECK.inr(Decimal(view['amount_excl_gst']))} excl. GST "
             f"({CHECK.inr(Decimal(view['amount_incl_gst']))} incl. GST), {CHECK.change_text(view['increase_pct'])}",
             f"Vendor: {view['vendor_code']} ({view['vendor_name']}); {view['quotes_compared']} usable quotes compared",
             "The finance agent took the recommended quote." if view["followed_recommendation"] else
             f"The finance agent did not take the recommended quote ({view['recommended_vendor_code']}). "
             f"Reason: {view['reason']}"]
    return lines


async def round2_view(session: AsyncSession, s: Selection) -> dict:
    vendor = await session.get(Vendor, s.vendor_id)
    rec = await session.get(Quote, s.recommended_quote_id) if s.recommended_quote_id else None
    rec_vendor = None
    if rec is not None:
        rec_vendor = await session.get(Vendor, (await session.get(RfqVendor, rec.rfq_vendor_id)).vendor_id)
    return {"approved_amount": str(s.approved_amount), "amount_excl_gst": str(s.amount_excl_gst),
            "amount_incl_gst": str(s.amount_incl_gst), "increase_pct": str(shown_increase_pct(s)),
            "vendor_code": vendor.vendor_code, "vendor_name": vendor.name,
            "quotes_compared": len(s.inputs or []), "followed_recommendation": s.chosen_quote_id == s.recommended_quote_id,
            "recommended_vendor_code": rec_vendor.vendor_code if rec_vendor else None, "reason": s.reason}


async def budget_recheck(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, *,
                         now: datetime | None = None, settings: Settings | None = None) -> dict:
    settings, now = settings or get_settings(), now or _now()
    ticket = await V.get_ticket(session, number)
    rfq = await _lock_rfq(session, ticket)
    s = await get_selection(session, rfq, lock=True)
    ticket = await V.get_ticket(session, number, lock=True)
    _assigned_only(ticket, agent_id)
    if s is None or s.status != "on_hold_budget":
        raise PurchaseError(409, "not_on_hold", f"{ticket.ticket_number} is not on hold for budget.")
    req = await session.get(Requisition, rfq.requisition_id)
    project = await session.get(Project, req.project_id)
    publish(session, "p2p.final_budget_recheck", ticket_number=ticket.ticket_number, by=str(agent_id))
    outcome = await _advance(session, identity, s, ticket, req, project, now, settings)
    await session.flush()
    return {"action": outcome, **_result(ticket, s)}


# ---------------------------------------------------------------- round 2 results (called by approval.py)
async def _for_approval(session: AsyncSession, approval: PartnerApproval) -> Selection | None:
    return await session.scalar(select(Selection).where(Selection.reapproval_id == approval.id)
                                .with_for_update().execution_options(populate_existing=True))


async def reapproved(session: AsyncSession, identity: IdentityClient, approval: PartnerApproval, ticket: Ticket,
                     req: Requisition, now: datetime) -> str | None:
    """A4: round 2 approved -> ready for the PO (no new RFQ), and the PO is raised (P2.4). Returns the outcome
    (po_raised | po_on_hold | on_hold_budget), or None when this approval is not a round 2."""
    s = await _for_approval(session, approval)
    if s is None:
        return None
    return await _ready(session, identity, s, ticket, req, now, get_settings(), by_reapproval=True)


async def approval_closed(session: AsyncSession, approval: PartnerApproval, ticket: Ticket, now: datetime) -> None:
    """A4: round 2 rejected or expired -> the ticket closes (approval.py) and so does the selection.
    P2.5: a sourcing selection waiting for this (first) approval closes too."""
    s = await _for_approval(session, approval)
    if s is None:
        s = await session.scalar(select(Selection).where(Selection.ticket_id == ticket.id,
                                                         Selection.status == "awaiting_approval")
                                 .with_for_update().execution_options(populate_existing=True))
    if s is None:
        return
    s.status, s.updated_at = "closed", now
    cancelled = await APPROVAL.cancel_ticket_reminders(session, ticket, now)   # P2.3a (7c): every timer, not one
    publish(session, "p2p.selection_closed", ticket_number=ticket.ticket_number, approval_id=str(approval.id),
            reason=approval.status, cancelled_timers=cancelled)


# ---------------------------------------------------------------- the chosen quote expires before the PO (Q3)
async def run_one(session: AsyncSession, reminder_id: int, rfq_id: uuid.UUID | None, now: datetime,
                  settings: Settings, identity: IdentityClient | None = None) -> int:
    rfq = await session.scalar(select(Rfq).where(Rfq.id == rfq_id).with_for_update()
                               .execution_options(populate_existing=True)) if rfq_id else None
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id).with_for_update()
                                  .execution_options(populate_existing=True))
    s = await get_selection(session, rfq) if rfq else None
    if s is None or s.status not in WAITING_FOR_PO or ticket.status in T.CLOSED:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0
    vendor = await session.get(Vendor, s.vendor_id)
    text = (f"The chosen quote from {_vendor_text(vendor.vendor_code, vendor.name)} for {ticket.ticket_number} "
            f"expired on {RFQ.shown(s.quote_expires_at)} and no purchase order has been sent yet. Please ask the vendor "
            "to confirm the price again before the order (automatic fresh quotes come in a later batch, P2.5).")
    await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    agent = await RFQ._agent(identity or IdentityClient(), ticket)
    if agent:
        await MAIL.send(session, kind="quote_validity_expired", to=[agent],
                        subject=f"{ticket.ticket_number}: the chosen quote has expired", body=text, ticket=ticket)
    publish(session, "p2p.quote_validity_expired", ticket_number=ticket.ticket_number,
            vendor_code=vendor.vendor_code, selection_status=s.status, agent_emailed=agent is not None)
    log.info("quote_validity_expired", extra={"ticket": ticket.ticket_number})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1
