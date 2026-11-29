"""Supervisor, stage 9 second part: the requester confirms the delivery (docs/P2P_DESIGN.md section 4 stage 9,
sections 6, 7, 12, 13; Batch P3.1, owner decisions 28 Nov). Plain rules, no AI.

  start()        called by invoices.py when the FIRST invoice of a PO is saved (complete or needs_review, Q4): the PO
                 date timers stop, the RT goes to Pending, the requester gets "The vendor has confirmed delivery;
                 please confirm you received the item.", and the timers are added: a customer note on days 1-3
                 (DELIVERY_CONFIRM_WAIT_DAYS), then ONE email to the assigned agent on day 4 (Q5). Days are P2P days
                 (1 day / TIME_SCALE). A second invoice or an unmatched email never calls this.
  run_one()      the P2P worker: delivery_reminder / delivery_agent_alert. Nothing is sent once an answer exists.
  confirm()      the requester (only the ticket's own requester, never the manager or the partner) answers on
                 My requests: received_ok (with the received date, default today) | damaged | wrong_item |
                 short_quantity (quantity received). The last three need a short description.
  record()       the ASSIGNED agent records the answer for the requester, with a reason ("confirmed by phone"); it
                 is marked "recorded by <agent> on behalf of <requester>". Only while there is no answer yet.
P3.1 only records the answer, with a customer note that acknowledges it (Q7: a problem answer also gives the agent
one work note and one email).
P3.2: confirmation ROUNDS (delivery_rounds). Round 1 starts with the first invoice; a replacement (return) or the
rest of a short delivery starts round n+1 (start(round_no=...)), with the same reminders. Each round has at most one
answer (UNIQUE ticket_id + round); nothing is deleted. Every answer runs the three-way match (match.maybe_run) in the
same transaction, with the PO row locked.
Lock order: purchase order -> ticket (as in invoices.py). Nothing here commits.
"""
import logging
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import (DeliveryConfirmation, DeliveryLine, DeliveryRound, Invoice, PoLine, PurchaseOrder, Reminder,
                        Ticket)
from app.settings import Settings, get_settings
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.delivery")

KINDS = ("delivery_reminder", "delivery_agent_alert")
OUTCOMES = ("received_ok", "damaged", "wrong_item", "short_quantity")
OUTCOME_TEXT = {"received_ok": "received and fine", "damaged": "damaged", "wrong_item": "wrong item",
                "short_quantity": "short quantity"}
CONDITION = {"received_ok": "ok", "damaged": "damaged", "wrong_item": "wrong_item", "short_quantity": "short"}
CONFIRM_NOTE = "The vendor has confirmed delivery; please confirm you received the item."
MAX_TEXT = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


def day(d: date) -> str:
    return d.strftime("%d %b %Y")


def qty(d: Decimal) -> str:
    return format(d.normalize(), "f")


# ---------------------------------------------------------------- start (the first invoice was saved)
async def start(session: AsyncSession, ticket: Ticket, po: PurchaseOrder, invoice: Invoice, now: datetime,
                settings: Settings, *, round_no: int = 1, started_by: str = "vendor_email",
                by_user: str | None = None, reason: str | None = None, email_id: uuid.UUID | None = None,
                note: str = CONFIRM_NOTE) -> int:
    """Returns how many reminders were added. The ticket and the PO are locked by the caller.
    P3.2: round_no > 1 is a new confirmation round (replacement, or the rest of a short delivery)."""
    from app.supervisor import approval as A
    from app.supervisor import po_replies as PO_REPLIES
    session.add(DeliveryRound(ticket_id=ticket.id, round=round_no, po_id=po.id, invoice_id=invoice.id,
                              started_by=started_by, started_by_user=by_user, email_id=email_id, reason=reason))
    stopped = await PO_REPLIES._stop_timers(session, po, now)      # the vendor has delivered: no date reminders
    await T.set_status(session, ticket, "pending", by=T.BOT, by_type="bot", reason="vendor confirmed delivery",
                       on_behalf_of=ticket.requester_id)
    await T.add_note(session, ticket, "customer", note, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    if round_no > 1:
        publish(session, "p2p.delivery_round_started", ticket_number=ticket.ticket_number, po_number=po.po_number,
                round=round_no, started_by=started_by, by=by_user or T.BOT,
                reason=F.mask_text(reason) if reason else None, invoice_id=str(invoice.id))
        log.info("delivery_round_started", extra={"ticket": ticket.ticket_number, "round": round_no})
    one_day = A.day_length(settings)
    every, wait = settings.delivery_reminder_every_days, settings.delivery_confirm_wait_days
    count = max(wait // every, 1)
    for seq in range(1, count + 1):
        session.add(Reminder(kind="delivery_reminder", ticket_id=ticket.id, po_id=po.id, invoice_id=invoice.id,
                             seq=seq, due_at=now + one_day * every * seq))
    alert_at = now + one_day * (wait + 1)                           # Q5: day 4, the day after the last reminder
    session.add(Reminder(kind="delivery_agent_alert", ticket_id=ticket.id, po_id=po.id, invoice_id=invoice.id,
                         seq=1, due_at=alert_at))
    publish(session, "p2p.delivery_confirmation_requested", ticket_number=ticket.ticket_number,
            po_number=po.po_number, invoice_id=str(invoice.id), reminders=count, agent_alert_at=alert_at.isoformat(),
            cancelled_po_timers=stopped, round=round_no)
    log.info("delivery_confirmation_requested", extra={"ticket": ticket.ticket_number, "reminders": count})
    return count


# ---------------------------------------------------------------- worker
def reminder_note(ticket: Ticket, last: bool) -> str:
    text = (f"Reminder: the vendor has confirmed delivery for {ticket.ticket_number}; please confirm you received "
            "the item (My requests).")
    return text + (" If we do not hear from you, the finance agent will contact you." if last else "")


async def current_round(session: AsyncSession, ticket_id: uuid.UUID) -> DeliveryRound | None:
    return await session.scalar(select(DeliveryRound).where(DeliveryRound.ticket_id == ticket_id)
                                .order_by(DeliveryRound.round.desc()).limit(1))


async def _confirmation(session: AsyncSession, ticket_id: uuid.UUID) -> DeliveryConfirmation | None:
    """The answer of the CURRENT round (P3.2), or None while the requester has not answered it."""
    rnd = await current_round(session, ticket_id)
    if rnd is None:
        return None
    return await session.scalar(select(DeliveryConfirmation).where(DeliveryConfirmation.ticket_id == ticket_id,
                                                                   DeliveryConfirmation.round == rnd.round))


async def run_one(session: AsyncSession, reminder_id: int, now: datetime, settings: Settings,
                  identity: IdentityClient | None = None) -> int:
    from app.supervisor import rfq as RFQ
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == reminder.po_id).with_for_update()
                              .execution_options(populate_existing=True))
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id).with_for_update()
                                  .execution_options(populate_existing=True))
    if ticket.status in T.CLOSED or await _confirmation(session, ticket.id) is not None:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0
    if reminder.kind == "delivery_reminder":
        last_seq = await session.scalar(select(func.max(Reminder.seq)).where(
            Reminder.invoice_id == reminder.invoice_id, Reminder.kind == "delivery_reminder"))
        last = reminder.seq == last_seq
        await T.add_note(session, ticket, "customer", reminder_note(ticket, last), author_id=T.BOT,
                         author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.delivery_reminder_sent", ticket_number=ticket.ticket_number, po_number=po.po_number,
                seq=reminder.seq, last=last)
        log.info("delivery_reminder_sent", extra={"ticket": ticket.ticket_number, "seq": reminder.seq})
    else:   # delivery_agent_alert, day 4 (Q5)
        identity = identity or IdentityClient()
        text = (f"The requester has not confirmed the delivery for {ticket.ticket_number} ({po.po_number}) "
                f"{settings.delivery_confirm_wait_days} days after the vendor's delivery email. Please contact the "
                "requester and record the confirmation on the ticket (Delivery and invoice > Record confirmation).")
        await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        agent = await RFQ._agent(identity, ticket)
        if agent:
            await MAIL.send(session, kind="delivery_agent_alert", to=[agent],
                            subject=f"{ticket.ticket_number}: delivery not confirmed by the requester", body=text,
                            ticket=ticket)
        publish(session, "p2p.delivery_agent_alerted", ticket_number=ticket.ticket_number, po_number=po.po_number,
                agent_emailed=agent is not None)
        log.info("delivery_agent_alerted", extra={"ticket": ticket.ticket_number})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


# ---------------------------------------------------------------- the answer
def ack_note(ticket: Ticket, outcome: str, received_date: date, received: Decimal | None, ordered: Decimal,
             unit: str, by_agent: bool) -> str:
    """The customer note after the answer (P3.1 only records it). No vendor name, no amounts."""
    n = ticket.ticket_number
    follow = " The finance team will follow up with the vendor."
    if outcome == "received_ok":
        text = f"Thank you. We have noted that you received the item for {n} on {day(received_date)}."
    elif outcome == "damaged":
        text = f"Thank you. We have noted that the item for {n} arrived damaged." + follow
    elif outcome == "wrong_item":
        text = f"Thank you. We have noted that a wrong item was delivered for {n}." + follow
    else:
        text = f"Thank you. We have noted that you received {qty(received)} of {qty(ordered)} {unit} for {n}." + follow
    return text + (" This was recorded by the finance agent on your behalf." if by_agent else "")


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _validate(body: dict, po: PurchaseOrder, ordered: Decimal, today: date) -> tuple[str, date, str | None,
                                                                                         Decimal | None]:
    errors = []
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "outcome", "message": "choose received_ok, damaged, wrong_item or short_quantity"}]})
    received_date = today
    if body.get("received_date"):
        try:
            received_date = date.fromisoformat(str(body["received_date"]))
        except ValueError:
            errors.append({"field": "received_date", "message": "must be a date like 2026-12-05"})
    if received_date > today:
        errors.append({"field": "received_date", "message": "cannot be in the future"})
    elif received_date < po.po_date:
        errors.append({"field": "received_date", "message": f"cannot be before the PO date {day(po.po_date)}"})
    description = _clean(body.get("description")) or None
    if outcome != "received_ok" and not description:
        errors.append({"field": "description", "message": "describe the problem in a few words"})
    if description and len(description) > MAX_TEXT:
        errors.append({"field": "description", "message": f"at most {MAX_TEXT} characters"})
    received = None
    if outcome == "short_quantity":
        try:
            received = Decimal(str(body.get("quantity_received")).strip())
            if not received.is_finite() or received != received.quantize(Decimal("0.001")):
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            errors.append({"field": "quantity_received", "message": "give the quantity you received"})
        else:
            if not Decimal("0") <= received < ordered:
                errors.append({"field": "quantity_received",
                               "message": f"must be 0 or more and less than the {qty(ordered)} ordered"})
    if errors:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": errors})
    return outcome, received_date, description, received


async def _record(session: AsyncSession, identity: IdentityClient, ticket: Ticket, body: dict, *, by: uuid.UUID,
                  by_type: str, reason: str | None, now: datetime) -> dict:
    from app.supervisor import purchase_order as PO
    from app.supervisor import rfq as RFQ
    po = await PO.get_po(session, ticket)
    if po is not None:
        po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == po.id).with_for_update()
                                  .execution_options(populate_existing=True))
    ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id).with_for_update()
                                  .execution_options(populate_existing=True))
    rnd = await current_round(session, ticket.id) if po is not None else None
    if rnd is None:
        raise PurchaseError(409, "not_awaiting_delivery",
                            f"{ticket.ticket_number} is not waiting for a delivery confirmation.")
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {ticket.ticket_number} is {ticket.status}.")
    if await _confirmation(session, ticket.id) is not None:
        raise PurchaseError(409, "already_confirmed", f"The delivery for {ticket.ticket_number} is already recorded.")
    lines = (await session.scalars(select(PoLine).where(PoLine.po_id == po.id).order_by(PoLine.line_no))).all()
    ordered = lines[0].quantity
    from app.supervisor.purchase_order import india_date
    outcome, received_date, description, received = _validate(body, po, ordered, india_date(now))

    by_name = requester_name = None
    if by_type == "agent":   # "recorded by <agent> on behalf of <requester>" (work names, section 13)
        agent_person = await identity.hierarchy(by)
        requester = await identity.hierarchy(ticket.requester_id)
        by_name = (agent_person or {}).get("full_name")
        requester_name = (requester or {}).get("full_name")
    conf = DeliveryConfirmation(ticket_id=ticket.id, round=rnd.round, po_id=po.id, invoice_id=rnd.invoice_id,
                                outcome=outcome,
                                received_date=received_date, description=description, recorded_by=str(by),
                                recorded_by_type=by_type, recorded_by_name=by_name, on_behalf_of=ticket.requester_id,
                                on_behalf_of_name=requester_name, reason=reason)
    session.add(conf)
    await session.flush()
    line_rows = []
    for i, line in enumerate(lines):
        got = received if (outcome == "short_quantity" and i == 0) else line.quantity
        row = DeliveryLine(confirmation_id=conf.id, line_no=line.line_no, quantity_ordered=line.quantity,
                           quantity_received=got, condition=CONDITION[outcome])
        session.add(row)
        line_rows.append(row)
    stopped = await session.execute(update(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.status == "due",
                                                           Reminder.kind.in_(KINDS))
                                    .values(status="cancelled", done_at=now))
    by_agent = by_type == "agent"
    await T.add_note(session, ticket, "customer",
                     ack_note(ticket, outcome, received_date, received, ordered, lines[0].unit, by_agent),
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    who = (f"recorded by {by_name or 'the finance agent'} on behalf of {requester_name or 'the requester'}"
           if by_agent else "answered by the requester")
    work = f"Delivery of {po.po_number}: {OUTCOME_TEXT[outcome]} ({who}), received on {day(received_date)}."
    if rnd.round > 1:
        work = f"Round {rnd.round}. " + work
    if outcome == "short_quantity":
        work += f" Received {qty(received)} of {qty(ordered)} {lines[0].unit}."
    if description:
        work += f" Description: {description}"
    if reason:
        work += f" Reason: {reason}"
    await T.add_note(session, ticket, "work", work, author_id=str(by), author_type="person",
                     on_behalf_of=ticket.requester_id)
    if outcome != "received_ok":     # Q7: one work note and one email to the agent
        agent = await RFQ._agent(identity, ticket)
        if agent:
            await MAIL.send(session, kind="delivery_problem", to=[agent],
                            subject=f"{ticket.ticket_number}: delivery reported as {OUTCOME_TEXT[outcome]}",
                            body=work, ticket=ticket)
    publish(session, "p2p.delivery_confirmed", ticket_number=ticket.ticket_number, po_number=po.po_number,
            outcome=outcome, received_date=received_date.isoformat(),
            lines=[{"line_no": r.line_no, "ordered": qty(r.quantity_ordered), "received": qty(r.quantity_received),
                    "condition": r.condition} for r in line_rows],
            by=str(by), by_type=by_type, on_behalf_of=str(ticket.requester_id), has_description=bool(description),
            reason=F.mask_text(reason) if reason else None, cancelled_reminders=stopped.rowcount or 0,
            round=rnd.round)
    log.info("delivery_confirmed", extra={"ticket": ticket.ticket_number, "outcome": outcome, "by_type": by_type})
    await session.flush()
    from app.supervisor import match as MATCH      # P3.2: the answer may complete the three-way match
    result = await MATCH.maybe_run(session, ticket, po, trigger="confirmation", settings=get_settings(),
                                   identity=identity, now=now)
    return {"action": "recorded", "ticket_number": ticket.ticket_number,
            "confirmation": confirmation_view(conf, line_rows),
            "match": {"passed": result.passed, "round": result.round} if result else None}


async def confirm(session: AsyncSession, identity: IdentityClient, user_id: uuid.UUID, number: str, body: dict,
                  *, now: datetime | None = None) -> dict:
    """Only the ticket's own requester. Someone else's ticket (the manager, the partner) answers 404."""
    from app.tickets import views as V
    wanted = V.normalise_number(number)
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == wanted, Ticket.ticket_type == "rt",
                                                       Ticket.requester_id == user_id)) if wanted else None
    if ticket is None:
        raise PurchaseError(404, "ticket_not_found", f"Ticket {number} does not exist.")
    return await _record(session, identity, ticket, body, by=user_id, by_type="requester", reason=None,
                         now=now or _now())


async def record(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, body: dict,
                 reason: str, *, now: datetime | None = None) -> dict:
    from app.supervisor import finalise as FIN
    from app.tickets import views as V
    reason = _clean(reason)
    if not reason:
        raise PurchaseError(422, "reason_required", "Give a reason (for example: confirmed by phone).")
    if len(reason) > MAX_TEXT:
        raise PurchaseError(422, "reason_too_long", f"At most {MAX_TEXT} characters.")
    ticket = await V.get_ticket(session, number)
    FIN._assigned_only(ticket, agent_id)
    return await _record(session, identity, ticket, body, by=agent_id, by_type="agent", reason=reason,
                         now=now or _now())


# ---------------------------------------------------------------- views
def confirmation_view(c: DeliveryConfirmation | None, lines: list[DeliveryLine]) -> dict | None:
    if c is None:
        return None
    return {"round": c.round, "outcome": c.outcome, "outcome_text": OUTCOME_TEXT[c.outcome],
            "received_date": c.received_date.isoformat(),
            "description": c.description, "recorded_by_type": c.recorded_by_type,
            "recorded_by_name": c.recorded_by_name, "on_behalf_of_name": c.on_behalf_of_name, "reason": c.reason,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "lines": [{"line_no": r.line_no, "quantity_ordered": qty(r.quantity_ordered),
                       "quantity_received": qty(r.quantity_received), "condition": r.condition} for r in lines]}


async def _lines_view(session: AsyncSession, c: DeliveryConfirmation) -> dict:
    lines = (await session.scalars(select(DeliveryLine).where(DeliveryLine.confirmation_id == c.id)
                                   .order_by(DeliveryLine.line_no))).all()
    return confirmation_view(c, list(lines))


async def confirmation_for(session: AsyncSession, ticket_id: uuid.UUID) -> dict | None:
    """The answer of the current round (P3.2)."""
    c = await _confirmation(session, ticket_id)
    return await _lines_view(session, c) if c is not None else None


async def earlier_confirmations(session: AsyncSession, ticket_id: uuid.UUID) -> list[dict]:
    """Answers of earlier rounds (a damaged item before its replacement), oldest first."""
    rnd = await current_round(session, ticket_id)
    if rnd is None or rnd.round == 1:
        return []
    rows = (await session.scalars(select(DeliveryConfirmation).where(DeliveryConfirmation.ticket_id == ticket_id,
                                                                     DeliveryConfirmation.round < rnd.round)
                                  .order_by(DeliveryConfirmation.round))).all()
    return [await _lines_view(session, c) for c in rows]


def _latest_by_ticket(rows) -> dict:
    out = {}
    for row in rows:
        if row.ticket_id not in out or row.round > out[row.ticket_id].round:
            out[row.ticket_id] = row
    return out


async def requester_views(session: AsyncSession, tickets: list[Ticket]) -> dict[uuid.UUID, dict]:
    """My requests: what the requester needs to answer, in batched queries. No amounts, no vendor.
    P3.2: per round, plus match_state in plain words (matched_closed | closed | vendor_correcting | short_waiting |
    return_replace)."""
    from app.supervisor import match as MATCH
    ids = [t.id for t in tickets]
    if not ids:
        return {}
    rounds = _latest_by_ticket((await session.scalars(select(DeliveryRound).where(
        DeliveryRound.ticket_id.in_(ids)))).all())
    if not rounds:
        return {}
    po_ids = list({r.po_id for r in rounds.values()})
    lines = {po_id: (q, unit) for po_id, q, unit in (await session.execute(
        select(PoLine.po_id, PoLine.quantity, PoLine.unit).where(PoLine.po_id.in_(po_ids),
                                                                PoLine.line_no == 1))).all()}
    answers = {(c.ticket_id, c.round): c for c in (await session.scalars(select(DeliveryConfirmation).where(
        DeliveryConfirmation.ticket_id.in_(list(rounds))))).all()}
    states = await MATCH.requester_state(session, [t for t in tickets if t.id in rounds])
    status = {t.id: t.status for t in tickets}
    out = {}
    for ticket_id, rnd in rounds.items():
        q, unit = lines.get(rnd.po_id, (None, None))
        c = answers.get((ticket_id, rnd.round))
        out[ticket_id] = {"awaiting_confirmation": c is None and status[ticket_id] not in T.CLOSED,
                          "quantity_ordered": qty(q) if q is not None else None, "unit": unit,
                          "answer": c.outcome if c else None, "answer_text": OUTCOME_TEXT[c.outcome] if c else None,
                          "received_date": c.received_date.isoformat() if c else None,
                          "recorded_by_type": c.recorded_by_type if c else None,
                          "round": rnd.round, "match_state": states.get(ticket_id)}
    return out


async def unconfirmed_after_alert(session: AsyncSession, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Attention flag delivery_unconfirmed: the day-4 agent email of the CURRENT round went and there is still no
    answer to that round."""
    if not ids:
        return set()
    rounds = _latest_by_ticket((await session.scalars(select(DeliveryRound).where(
        DeliveryRound.ticket_id.in_(ids)))).all())
    alerted = set()
    for ticket_id, created in (await session.execute(select(Reminder.ticket_id, Reminder.created_at).where(
            Reminder.ticket_id.in_(ids), Reminder.kind == "delivery_agent_alert", Reminder.status == "done"))).all():
        rnd = rounds.get(ticket_id)
        if rnd is None or created >= rnd.created_at:
            alerted.add(ticket_id)
    if not alerted:
        return set()
    answered = {c.ticket_id for c in (await session.scalars(select(DeliveryConfirmation).where(
        DeliveryConfirmation.ticket_id.in_(list(alerted))))).all()
                if rounds.get(c.ticket_id) is None or c.round == rounds[c.ticket_id].round}
    return alerted - answered
