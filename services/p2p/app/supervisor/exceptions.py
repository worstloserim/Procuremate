"""Supervisor, stage 10: the agent's decisions on an exception (EX) ticket (docs/P2P_DESIGN.md sections 4 stage 10,
6, 12, 13; Batch P3.2, owner decisions 28/29 Nov). Every exception ends in a person's decision; nothing is accepted
automatically. Only the ASSIGNED agent of the RT acts (others reassign the RT first; its FT and EX follow).

  resolve()            Close as resolved, with a reason (e.g. credit note received). The EX closes AND the RT closes
                       ("Your request RT… is now closed."); every pending timer of the RT is cancelled (owner change
                       4); the FT gets "Match not passed; closed by agent decision: <reason>. Ready for payment on
                       <due>." and p2p.exception_resolved carries match_passed=false (owner change 2). Trace
                       exception_resolved.
  email_vendor()       sends the same fixed-template email again (agent in CC).
  record_return()      return EX: "Returned on <date>" with a note (p2p.return_recorded).
  delivered()          return EX: the replacement is delivered; short EX: the rest is delivered. Starts a new
                       confirmation round (start_round), so the requester confirms again.
  rest_coming()        short EX: the vendor will send the rest; the vendor's next delivery email with the SAME invoice
                       number then starts the new round instead of counting as a corrected invoice.
  close_undelivered()  short EX: the undelivered quantity is closed with a reason; from now on the match expects the
                       quantity received (basis received_qty), so a corrected invoice for it can pass. Releasing the
                       budget for the rest is Phase 4.
Lock order: purchase order -> RT -> EX ticket -> exception row. Nothing here commits.
"""
import logging
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import (DeliveryLine, EmailMessage, ExceptionCase, Invoice, MatchResult, PoLine, PurchaseOrder,
                        Ticket, Vendor)
from app.settings import Settings, get_settings
from app.supervisor import delivery as DELIVERY
from app.supervisor import match as MATCH
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.exceptions")

MAX_TEXT = 500
REPLACEMENT_NOTE = "The replacement for {n} is delivered; please confirm you received it (My requests)."
REST_NOTE = "The rest of your order for {n} is delivered; please confirm what you have received now (My requests)."
RESOLVED_NOTE = "Your request {n} is now closed."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: str | None, what: str = "a reason") -> str:
    value = " ".join((value or "").split())
    if not value:
        raise PurchaseError(422, "reason_required", f"Give {what}.")
    if len(value) > MAX_TEXT:
        raise PurchaseError(422, "reason_too_long", f"At most {MAX_TEXT} characters.")
    return value


# ---------------------------------------------------------------- the new confirmation round (shared)
async def start_round(session: AsyncSession, rt: Ticket, po: PurchaseOrder, invoice: Invoice, ex: ExceptionCase,
                      now: datetime, settings: Settings, *, email: EmailMessage | None = None,
                      by: str | None = None, reason: str | None = None) -> bool:
    """Round n+1 after a replacement or the rest of a short delivery. False (with a work note) while the requester
    has not answered the current round yet: one round at a time."""
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    rnd = await DELIVERY.current_round(session, rt.id)
    if rnd is None or await MATCH.round_confirmation(session, rt.id, rnd.round) is None:
        await T.add_note(session, ex_ticket, "work", "A new delivery came in, but the requester has not answered the "
                                                     "current confirmation yet; no new round was started.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=rt.requester_id)
        return False
    note = (REPLACEMENT_NOTE if ex.kind == "return" else REST_NOTE).format(n=rt.ticket_number)
    await DELIVERY.start(session, rt, po, invoice, now, settings, round_no=rnd.round + 1,
                         started_by="agent" if by else "vendor_email", by_user=by, reason=reason,
                         email_id=email.id if email else None, note=note)
    what = "replacement" if ex.kind == "return" else "rest of the order"
    source = f"recorded by the finance agent (reason: {reason})" if by else "the vendor's delivery email"
    for t in (rt, ex_ticket):
        await T.add_note(session, t, "work", f"Delivery round {rnd.round + 1} started: the {what} is delivered "
                                             f"({source}). The requester is asked to confirm again.",
                         author_id=by or T.BOT, author_type="person" if by else "bot", on_behalf_of=rt.requester_id)
    ex.updated_at = now
    return True


# ---------------------------------------------------------------- load (assigned agent only)
async def _load(session: AsyncSession, agent_id: uuid.UUID, number: str):
    from app.supervisor import finalise as FIN
    from app.tickets import views as V
    ex_ticket = await V.get_ticket(session, number)
    if ex_ticket.ticket_type != "exception":
        raise PurchaseError(404, "exception_not_found", f"{ex_ticket.ticket_number} is not an exception ticket.")
    ex = await session.scalar(select(ExceptionCase).where(ExceptionCase.ex_ticket_id == ex_ticket.id))
    if ex is None:
        raise PurchaseError(404, "exception_not_found", f"{ex_ticket.ticket_number} is not an exception ticket.")
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == ex.po_id).with_for_update()
                              .execution_options(populate_existing=True))
    rt = await session.scalar(select(Ticket).where(Ticket.id == ex.rt_ticket_id).with_for_update()
                              .execution_options(populate_existing=True))
    ex_ticket = await V.get_ticket(session, number, lock=True)
    ex = await session.scalar(select(ExceptionCase).where(ExceptionCase.id == ex.id).with_for_update()
                              .execution_options(populate_existing=True))
    FIN._assigned_only(rt, agent_id)
    if ex.status != "open" or rt.status in T.CLOSED:
        raise PurchaseError(409, "exception_closed", f"{ex_ticket.ticket_number} is already closed.")
    return ex_ticket, ex, rt, po


def _kind(ex: ExceptionCase, ex_ticket: Ticket, *kinds: str) -> None:
    if ex.kind not in kinds:
        names = " or ".join(MATCH.KIND_TEXT[k] for k in kinds)
        raise PurchaseError(409, "wrong_exception_kind", f"{ex_ticket.ticket_number} is about "
                                                         f"{MATCH.KIND_TEXT[ex.kind]}; this action is for {names}.")


async def _notes(session, tickets: list[Ticket], text: str, agent_id: uuid.UUID, rt: Ticket) -> None:
    for t in tickets:
        await T.add_note(session, t, "work", text, author_id=str(agent_id), author_type="person",
                         on_behalf_of=rt.requester_id)


# ---------------------------------------------------------------- actions
async def resolve(session: AsyncSession, agent_id: uuid.UUID, number: str, reason: str,
                  *, now: datetime | None = None) -> dict:
    reason = _text(reason)
    now = now or _now()
    ex_ticket, ex, rt, po = await _load(session, agent_id, number)
    ft = await session.get(Ticket, ex.ft_ticket_id)
    inv = await MATCH.current_invoice(session, po.id)
    last = await session.get(MatchResult, ex.last_match_id)
    trace = await record_trace(
        session, kind="exception_resolved", trigger="agent_request",
        context={"ticket": ex_ticket.ticket_number, "rt": rt.ticket_number, "kind": ex.kind,
                 "differences": last.differences if last else []},
        proposal={"action": "close_as_resolved"}, resolution={"match_passed": False, "reason": reason},
        decided_by=str(agent_id), decided_by_type="person",
        links=[("ticket", rt.ticket_number), ("ticket", ex_ticket.ticket_number)])
    stopped = await MATCH.cancel_timers(session, rt, now)
    await MATCH.close_exception(session, ex, resolution="agent_resolved", by=str(agent_id), reason=reason, now=now,
                                note=f"Closed as resolved by the finance agent. Reason: {reason}", match_passed=False,
                                ft_ticket_number=ft.ticket_number, trace_id=str(trace.id),
                                cancelled_reminders=stopped, rt_closed=True)
    await T.set_status(session, rt, "closed", by=str(agent_id), by_type="person",
                       reason=f"exception {ex_ticket.ticket_number} resolved by the finance agent",
                       on_behalf_of=rt.requester_id)
    await T.add_note(session, rt, "customer", RESOLVED_NOTE.format(n=rt.ticket_number), author_id=T.BOT,
                     author_type="bot", on_behalf_of=rt.requester_id)
    await T.add_note(session, rt, "work", f"Exception {ex_ticket.ticket_number} closed as resolved by the finance "
                                          f"agent; the ticket is closed. Reason: {reason}",
                     author_id=str(agent_id), author_type="person", on_behalf_of=rt.requester_id)
    due = MATCH._due_text(inv) if inv else "the due date (no invoice on record)"
    await T.add_note(session, ft, "work", f"Match not passed; closed by agent decision: {reason}. Ready for payment "
                                          f"on {due}.", author_id=str(agent_id), author_type="person",
                     on_behalf_of=rt.requester_id)
    await session.flush()
    from app.supervisor import payments as PAYMENTS   # P4.1: penalty worked out, payment timers on the FT
    await PAYMENTS.schedule(session, ft, now=now, trigger="agent_decision")
    return {"action": "resolved", "ticket_number": ex_ticket.ticket_number, "rt_ticket_number": rt.ticket_number,
            "match_passed": False}


async def email_vendor(session: AsyncSession, agent_id: uuid.UUID, number: str, identity: IdentityClient | None = None,
                       *, now: datetime | None = None) -> dict:
    now = now or _now()
    ex_ticket, ex, rt, po = await _load(session, agent_id, number)
    last = await session.get(MatchResult, ex.last_match_id)
    vendor = await session.get(Vendor, po.vendor_id)
    inv = await session.get(Invoice, last.invoice_id)
    d_lines = (await session.scalars(select(DeliveryLine).where(DeliveryLine.confirmation_id ==
                                                                last.confirmation_id))).all()
    po_lines = (await session.scalars(select(PoLine).where(PoLine.po_id == po.id).order_by(PoLine.line_no))).all()
    conf = None
    sent = await MATCH.email_vendor(session, ex, ex_ticket, rt, po, vendor, inv, last, conf, list(d_lines),
                                    list(po_lines), identity, now)
    if not sent:
        raise PurchaseError(409, "no_quote_email", f"Vendor {vendor.vendor_code} has no quote email (Data admin > "
                                                   "Vendors).")
    await T.add_note(session, ex_ticket, "work", "The vendor was emailed again by the finance agent.",
                     author_id=str(agent_id), author_type="person", on_behalf_of=rt.requester_id)
    publish(session, "p2p.exception_vendor_emailed", ticket_number=ex_ticket.ticket_number,
            rt_ticket_number=rt.ticket_number, kind=ex.kind, vendor_code=vendor.vendor_code, by=str(agent_id))
    log.info("exception_vendor_emailed", extra={"ticket": ex_ticket.ticket_number})
    await session.flush()
    return {"action": "vendor_emailed", "ticket_number": ex_ticket.ticket_number}


async def record_return(session: AsyncSession, agent_id: uuid.UUID, number: str, returned_on: str, note: str,
                        *, now: datetime | None = None) -> dict:
    from app.supervisor.purchase_order import india_date
    note = _text(note, "a note")
    now = now or _now()
    try:
        when = date.fromisoformat(str(returned_on))
    except ValueError:
        raise PurchaseError(422, "invalid_date", "Returned on: a date like 2026-12-05.") from None
    ex_ticket, ex, rt, po = await _load(session, agent_id, number)
    _kind(ex, ex_ticket, "return")
    if ex.returned_on is not None:
        raise PurchaseError(409, "already_returned", f"The return was already recorded ({ex.returned_on:%d %b %Y}).")
    if when > india_date(now) or when < po.po_date:
        raise PurchaseError(422, "invalid_date", f"Returned on cannot be in the future or before the PO date "
                                                 f"{po.po_date:%d %b %Y}.")
    ex.returned_on, ex.return_note, ex.updated_at = when, note, now
    await _notes(session, [rt, ex_ticket], f"Returned on {when:%d %b %Y}. Note: {note}", agent_id, rt)
    await T.add_note(session, rt, "customer", f"The item for {rt.ticket_number} was returned to the vendor on "
                                              f"{when:%d %b %Y}. We will ask you to confirm again when the replacement "
                                              "arrives.", author_id=T.BOT, author_type="bot",
                     on_behalf_of=rt.requester_id)
    publish(session, "p2p.return_recorded", ticket_number=ex_ticket.ticket_number, rt_ticket_number=rt.ticket_number,
            po_number=po.po_number, returned_on=when.isoformat(), note=F.mask_text(note), by=str(agent_id))
    log.info("return_recorded", extra={"ticket": ex_ticket.ticket_number})
    await session.flush()
    return {"action": "return_recorded", "ticket_number": ex_ticket.ticket_number, "returned_on": when.isoformat()}


async def delivered(session: AsyncSession, agent_id: uuid.UUID, number: str, reason: str,
                    *, settings: Settings | None = None, now: datetime | None = None) -> dict:
    """The agent records the replacement (return) or the rest (short) as delivered: a new confirmation round."""
    reason = _text(reason)
    settings, now = settings or get_settings(), now or _now()
    ex_ticket, ex, rt, po = await _load(session, agent_id, number)
    _kind(ex, ex_ticket, "return", "short")
    inv = await MATCH.current_invoice(session, po.id)
    rnd = await DELIVERY.current_round(session, rt.id)
    if inv is None or rnd is None or await MATCH.round_confirmation(session, rt.id, rnd.round) is None:
        raise PurchaseError(409, "waiting_for_requester", "The requester has not answered the current delivery "
                                                          "confirmation yet.")
    if ex.kind == "short":
        ex.rest_expected = True
    await start_round(session, rt, po, inv, ex, now, settings, by=str(agent_id), reason=reason)
    publish(session, "p2p.exception_updated", ticket_number=ex_ticket.ticket_number,
            rt_ticket_number=rt.ticket_number, action="delivered", previous_kind=ex.kind, kind=ex.kind,
            round=rnd.round + 1, reason=F.mask_text(reason), by=str(agent_id))
    log.info("exception_updated", extra={"ticket": ex_ticket.ticket_number, "kind": ex.kind})
    await session.flush()
    return {"action": "round_started", "ticket_number": ex_ticket.ticket_number, "round": rnd.round + 1}


async def rest_coming(session: AsyncSession, agent_id: uuid.UUID, number: str, *, now: datetime | None = None) -> dict:
    now = now or _now()
    ex_ticket, ex, rt, po = await _load(session, agent_id, number)
    _kind(ex, ex_ticket, "short")
    if ex.rest_expected:
        return {"action": "unchanged", "ticket_number": ex_ticket.ticket_number}
    ex.rest_expected, ex.updated_at = True, now
    await _notes(session, [ex_ticket], "The vendor will send the rest (recorded by the finance agent). Their next "
                                       "delivery email with the same invoice number starts a new confirmation round.",
                 agent_id, rt)
    publish(session, "p2p.exception_updated", ticket_number=ex_ticket.ticket_number,
            rt_ticket_number=rt.ticket_number, action="rest_coming", previous_kind=ex.kind, kind=ex.kind,
            by=str(agent_id))
    log.info("exception_updated", extra={"ticket": ex_ticket.ticket_number, "kind": ex.kind})
    await session.flush()
    return {"action": "rest_coming", "ticket_number": ex_ticket.ticket_number}


async def close_undelivered(session: AsyncSession, agent_id: uuid.UUID, number: str, reason: str,
                            identity: IdentityClient | None = None, *, settings: Settings | None = None,
                            now: datetime | None = None) -> dict:
    reason = _text(reason)
    settings, now = settings or get_settings(), now or _now()
    ex_ticket, ex, rt, po = await _load(session, agent_id, number)
    _kind(ex, ex_ticket, "short")
    if ex.undelivered_closed_qty is not None:
        raise PurchaseError(409, "already_closed", "The undelivered quantity is already closed.")
    rnd = await DELIVERY.current_round(session, rt.id)
    conf = await MATCH.round_confirmation(session, rt.id, rnd.round) if rnd else None
    if conf is None or conf.outcome != "short_quantity":
        raise PurchaseError(409, "not_short", "The latest delivery answer is not a short quantity.")
    lines = (await session.scalars(select(DeliveryLine).where(DeliveryLine.confirmation_id == conf.id))).all()
    rest = sum((l.quantity_ordered - l.quantity_received for l in lines), Decimal("0"))
    got = sum((l.quantity_received for l in lines), Decimal("0"))
    ex.undelivered_closed_qty, ex.undelivered_reason, ex.rest_expected, ex.updated_at = rest, reason, False, now
    ft = await session.get(Ticket, ex.ft_ticket_id)
    await _notes(session, [rt, ex_ticket, ft],
                 f"Undelivered quantity closed by the finance agent: {MATCH.qty(rest)} not delivered, "
                 f"{MATCH.qty(got)} received. The match now expects an invoice for the {MATCH.qty(got)} received "
                 f"(budget release in Phase 4). Reason: {reason}", agent_id, rt)
    publish(session, "p2p.exception_updated", ticket_number=ex_ticket.ticket_number,
            rt_ticket_number=rt.ticket_number, action="close_undelivered", previous_kind=ex.kind, kind=ex.kind,
            undelivered_quantity=MATCH.qty(rest), received_quantity=MATCH.qty(got), reason=F.mask_text(reason),
            by=str(agent_id))
    log.info("exception_updated", extra={"ticket": ex_ticket.ticket_number, "kind": ex.kind})
    await session.flush()
    result = await MATCH.maybe_run(session, rt, po, trigger="undelivered_closed", settings=settings,
                                   identity=identity, now=now)
    return {"action": "undelivered_closed", "ticket_number": ex_ticket.ticket_number,
            "undelivered_quantity": MATCH.qty(rest), "match": {"passed": result.passed} if result else None}
