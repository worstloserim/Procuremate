"""Supervisor, stage 10: the three-way match (docs/P2P_DESIGN.md section 4 stage 10, sections 5, 6, 7, 10, 13;
Batch P3.2, owner decisions 28/29 Nov). Plain rules, no AI: the comparison is check.three_way_match().

  maybe_run()   runs the match when the PO has a usable invoice (complete, i.e. complete or reviewed) AND the latest
                delivery round has the requester's (or the agent's) answer. Called with the PO row already locked
                FOR UPDATE, in the same transaction as the change that made it possible: the invoice read, Mark
                reviewed, an agent correction, the delivery answer, Set aside, Close undelivered quantity, or the
                p0013 catch-up timer (kind match_due). Every caller locks the PO first, so an invoice and a
                confirmation arriving at the same moment are serialised; UNIQUE (invoice, confirmation, basis) is the
                last word, so one pair is matched once (a repeat returns the stored result).
                It waits while the invoice needs review, and while a second invoice of the PO is not set aside
                (owner, 29 Nov: no double-payment path).
  passed        the RT closes ("Your order is delivered and matched; this request is now closed."), every pending
                timer of the RT is cancelled (owner change 4), an open EX closes, the FT ticket stays open with
                "Ready for payment on <due date>", and the agent gets one email (section 7).
  failed        one EX ticket (child of the FT) lists every difference: kind return (damaged / wrong item) > short
                (less received than ordered) > mismatch. A later failure while the EX is open updates that EX and its
                kind (owner change 3; the earlier kind is kept in the note and the event). The vendor gets a FIXED
                template email (agent in CC, reference "PO… / RT…", no bank details); the RT stays Pending.
The FT ticket opens at the partner's approval (P4.1); the match opens it for RTs approved before P4.1. When the
match passes, payments.schedule() works out the penalty and sets the payment timers on the FT (P4.1).
Events: p2p.match_passed, p2p.match_failed, p2p.exception_raised, p2p.exception_updated, p2p.exception_resolved.
Trace: match_result (bot). Events and logs carry ids, codes, amounts and counts; no bank data, address or email.
Nothing here commits.
"""
import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient, IdentityUnavailable
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import (DeliveryConfirmation, DeliveryLine, DeliveryRound, EmailMessage, ExceptionCase, Invoice,
                        InvoiceLine, MatchResult, PoLine, PurchaseOrder, Reminder, Ticket, TicketLink, Vendor)
from app.settings import Settings, get_settings
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T

log = logging.getLogger("p2p.match")

KINDS = ("match_due",)
EX_KINDS = ("mismatch", "short", "return")
KIND_TEXT = {"mismatch": "invoice does not match", "short": "short quantity", "return": "return and replacement"}
PASS_NOTE = "Your order is delivered and matched; this request is now closed."
INACTIVE_INVOICES = ("superseded", "set_aside")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def day(d) -> str:
    return d.strftime("%d %b %Y")


def qty(d: Decimal) -> str:
    return format(d.normalize(), "f")


# ---------------------------------------------------------------- lookups
async def invoices_of(session: AsyncSession, po_id: uuid.UUID) -> list[Invoice]:
    return list((await session.scalars(select(Invoice).where(Invoice.po_id == po_id).order_by(Invoice.created_at)
                                       .execution_options(populate_existing=True))).all())


def _second(inv: Invoice) -> bool:
    return bool((inv.flags or {}).get("second_invoice"))


async def current_invoice(session: AsyncSession, po_id: uuid.UUID) -> Invoice | None:
    """The invoice the match uses: the latest one that is not superseded, set aside or a second invoice."""
    usable = [i for i in await invoices_of(session, po_id) if i.status not in INACTIVE_INVOICES and not _second(i)]
    return usable[-1] if usable else None


async def blocking_invoices(session: AsyncSession, po_id: uuid.UUID) -> list[Invoice]:
    """Second invoices that are not set aside yet: they block the match (owner, 29 Nov)."""
    return [i for i in await invoices_of(session, po_id) if _second(i) and i.status not in INACTIVE_INVOICES]


async def current_round(session: AsyncSession, ticket_id: uuid.UUID) -> DeliveryRound | None:
    return await session.scalar(select(DeliveryRound).where(DeliveryRound.ticket_id == ticket_id)
                                .order_by(DeliveryRound.round.desc()).limit(1))


async def round_confirmation(session: AsyncSession, ticket_id: uuid.UUID, round_no: int) -> DeliveryConfirmation | None:
    return await session.scalar(select(DeliveryConfirmation).where(DeliveryConfirmation.ticket_id == ticket_id,
                                                                   DeliveryConfirmation.round == round_no))


async def open_exception(session: AsyncSession, rt_id: uuid.UUID, *, lock: bool = False) -> ExceptionCase | None:
    query = select(ExceptionCase).where(ExceptionCase.rt_ticket_id == rt_id, ExceptionCase.status == "open")
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def finance_ticket(session: AsyncSession, rt: Ticket) -> Ticket | None:
    found = await T.children(session, rt, "finance_tracking")
    return found[0] if found else None


async def ensure_ft(session: AsyncSession, rt: Ticket, *, opened_by: str = "match") -> Ticket:
    """The RT's finance tracking ticket, opened now if it does not exist yet (assigned to the RT's agent).
    P4.1: it opens when the partner approves (opened_by="approval", design stage 5); the match still opens it for
    RTs approved before P4.1 (opened_by="match"). One FT per RT either way (ux_tickets_requisition_type)."""
    ft = await finance_ticket(session, rt)
    if ft is None:
        why = "the partner approved the request" if opened_by == "approval" else "the three-way match first ran"
        ft = await T.raise_child(session, rt, "finance_tracking",
                                 reason=f"{'approval' if opened_by == 'approval' else 'three-way match'} for "
                                        f"{rt.ticket_number}")
        await T.add_note(session, ft, "work", f"Finance tracking ticket for {rt.ticket_number}: opened when {why}. "
                                              "The payment is recorded here.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=rt.requester_id)
    return ft


async def basis_for(session: AsyncSession, rt_id: uuid.UUID) -> str:
    """received_qty once the agent closed the undelivered quantity of a short delivery; po_qty otherwise."""
    closed = await session.scalar(select(ExceptionCase.id).where(ExceptionCase.rt_ticket_id == rt_id,
                                                                 ExceptionCase.undelivered_closed_qty.is_not(None))
                                  .limit(1))
    return "received_qty" if closed else "po_qty"


async def cancel_timers(session: AsyncSession, rt: Ticket, now: datetime) -> int:
    """Owner change 4 (29 Nov): every pending timer of the RT (delivery reminders, agent alert, PO timers, ...)."""
    stopped = await session.execute(update(Reminder).where(Reminder.ticket_id == rt.id, Reminder.status == "due")
                                    .values(status="cancelled", done_at=now))
    return stopped.rowcount or 0


async def _agent(identity: IdentityClient | None, ticket: Ticket) -> dict | None:
    """The assigned agent for an email; fail-soft (Identity down -> no email, the work notes still tell)."""
    from app.supervisor import rfq as RFQ
    try:
        return await RFQ._agent(identity or IdentityClient(), ticket)
    except IdentityUnavailable:
        log.warning("match_agent_unavailable", extra={"ticket": ticket.ticket_number})
        return None


def _due_text(inv: Invoice) -> str:
    return day(inv.due_date) if inv.due_date else "the due date (not known yet: set the payment days on the invoice)"


# ---------------------------------------------------------------- run
async def maybe_run(session: AsyncSession, ticket: Ticket, po: PurchaseOrder, *, trigger: str,
                    settings: Settings | None = None, identity: IdentityClient | None = None,
                    now: datetime | None = None) -> MatchResult | None:
    """None when the match cannot run yet; the stored result when this invoice + answer were matched before."""
    settings, now = settings or get_settings(), now or _now()
    if ticket.ticket_type != "rt" or ticket.status in T.CLOSED:
        return None
    inv = await current_invoice(session, po.id)
    if inv is None or inv.status != "complete":
        return None
    if await blocking_invoices(session, po.id):
        log.info("match_waiting", extra={"ticket": ticket.ticket_number, "reason": "second_invoice"})
        return None
    rnd = await current_round(session, ticket.id)
    conf = await round_confirmation(session, ticket.id, rnd.round) if rnd else None
    if conf is None:
        return None
    basis = await basis_for(session, ticket.id)
    existing = await _stored(session, inv.id, conf.id, basis)
    if existing is not None:
        return existing

    po_lines = (await session.scalars(select(PoLine).where(PoLine.po_id == po.id).order_by(PoLine.line_no))).all()
    inv_lines = (await session.scalars(select(InvoiceLine).where(InvoiceLine.invoice_id == inv.id)
                                       .order_by(InvoiceLine.line_no))).all()
    d_lines = (await session.scalars(select(DeliveryLine).where(DeliveryLine.confirmation_id == conf.id)
                                     .order_by(DeliveryLine.line_no))).all()
    tolerance = settings.match_total_tolerance_inr
    passed, diffs = CHECK.three_way_match(list(po_lines), list(inv_lines), list(d_lines),
                                          grand_total=inv.grand_total, tolerance=tolerance, basis=basis)
    ft = await ensure_ft(session, ticket)
    result = MatchResult(ticket_id=ticket.id, po_id=po.id, invoice_id=inv.id, confirmation_id=conf.id,
                         round=conf.round, passed=passed, differences=diffs, tolerance_inr=tolerance, basis=basis,
                         trigger=trigger, created_at=now)     # the run's own time: "latest" is always the last run
    try:
        async with session.begin_nested():          # the unique index is the last word on "matched once"
            session.add(result)
            await session.flush()
    except IntegrityError:
        log.info("match_race", extra={"ticket": ticket.ticket_number})
        return await _stored(session, inv.id, conf.id, basis)

    vendor = await session.get(Vendor, po.vendor_id)
    trace = await record_trace(
        session, kind="match_result", trigger=trigger,
        context={"ticket": ticket.ticket_number, "po_number": po.po_number, "invoice_id": str(inv.id),
                 "confirmation_id": str(conf.id), "round": conf.round, "outcome": conf.outcome, "basis": basis,
                 "tolerance_inr": CHECK.plain(CHECK._money(tolerance))},
        proposal={"rule": "exact quantity, unit price and GST; grand total within tolerance", "passed": passed,
                  "differences": diffs},
        resolution={"passed": passed}, decided_by=T.BOT, decided_by_type="bot",
        links=[("ticket", ticket.ticket_number), ("vendor", vendor.vendor_code)])
    if passed:
        await _passed(session, ticket, ft, po, vendor, inv, conf, result, trace, now, identity)
    else:
        await _failed(session, ticket, ft, po, vendor, inv, conf, list(d_lines), list(po_lines), result, trace, now,
                      identity)
    await session.flush()
    return result


async def _stored(session: AsyncSession, invoice_id, confirmation_id, basis) -> MatchResult | None:
    return await session.scalar(select(MatchResult).where(MatchResult.invoice_id == invoice_id,
                                                          MatchResult.confirmation_id == confirmation_id,
                                                          MatchResult.basis == basis))


def _event_base(ticket: Ticket, ft: Ticket, po: PurchaseOrder, vendor: Vendor, inv: Invoice, result: MatchResult,
                trace) -> dict:
    return {"ticket_number": ticket.ticket_number, "ft_ticket_number": ft.ticket_number, "po_number": po.po_number,
            "vendor_code": vendor.vendor_code, "invoice_id": str(inv.id),
            "invoice_number": F.mask_text(inv.invoice_number) if inv.invoice_number else None,
            "confirmation_id": str(result.confirmation_id), "round": result.round, "match_id": str(result.id),
            "basis": result.basis, "tolerance_inr": CHECK.plain(CHECK._money(result.tolerance_inr)),
            "trigger": result.trigger,
            "trace_id": str(trace.id)}


async def _passed(session, ticket, ft, po, vendor, inv, conf, result, trace, now, identity) -> None:
    ex = await open_exception(session, ticket.id, lock=True)
    if ex is not None:
        await close_exception(session, ex, resolution="match_passed", by=T.BOT, reason=None, now=now,
                              note=f"Three-way match passed (round {result.round}): the invoice, the PO and the "
                                   "delivery agree. Exception closed.", match_passed=True,
                              ft_ticket_number=ft.ticket_number, match_id=str(result.id))
    stopped = await cancel_timers(session, ticket, now)
    await T.set_status(session, ticket, "closed", by=T.BOT, by_type="bot", reason="delivered and matched",
                       on_behalf_of=ticket.requester_id)
    await T.add_note(session, ticket, "customer", PASS_NOTE, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    number = inv.invoice_number or "(no number)"
    await T.add_note(session, ticket, "work",
                     f"Three-way match passed (round {result.round}): {po.po_number}, invoice {number}, delivery "
                     f"{'received' if conf.outcome == 'received_ok' else conf.outcome.replace('_', ' ')}. "
                     f"The ticket is closed; {ft.ticket_number} tracks the payment.",
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    ready = f"Match passed for {ticket.ticket_number} ({po.po_number}, invoice {number}). Ready for payment on " \
            f"{_due_text(inv)}."
    await T.add_note(session, ft, "work", ready, author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    agent = await _agent(identity, ticket)
    if agent:   # section 7: "Match passed -> agent: delivered, ticket closing, please pay on the due date"
        await MAIL.send(session, kind="match_passed", to=[agent],
                        subject=f"{ticket.ticket_number}: delivered and matched, please pay on the due date",
                        body=ready + f" Record the payment on {ft.ticket_number}.", ticket=ft)
    publish(session, "p2p.match_passed", **_event_base(ticket, ft, po, vendor, inv, result, trace),
            due_date=inv.due_date.isoformat() if inv.due_date else None,
            ex_ticket_closed=ex is not None, cancelled_reminders=stopped, agent_emailed=agent is not None)
    log.info("match_passed", extra={"ticket": ticket.ticket_number, "round": result.round})
    from app.supervisor import payments as PAYMENTS   # P4.1: penalty worked out, payment timers on the FT
    await session.flush()
    await PAYMENTS.schedule(session, ft, now=now, trigger="match_passed")


def failure_kind(diffs: list[dict], conf: DeliveryConfirmation, d_lines: list, basis: str) -> str:
    if any(d["field"] == "condition" for d in diffs):
        return "return"
    if basis == "po_qty" and any(d.quantity_received < d.quantity_ordered for d in d_lines):
        return "short"
    return "mismatch"


CUSTOMER_NOTES = {
    "mismatch": "The vendor is correcting the invoice for {n}; we will update you.",
    "short": "We have asked the vendor about the missing quantity for {n}; we will update you.",
    "return": "The item for {n} will be returned to the vendor and replaced. We will ask you to confirm again when the "
              "replacement arrives.",
}


async def _failed(session, ticket, ft, po, vendor, inv, conf, d_lines, po_lines, result, trace, now,
                  identity) -> None:
    kind = failure_kind(result.differences, conf, d_lines, result.basis)
    lines = [CHECK.difference_text(d, result.basis) for d in result.differences]
    ex = await open_exception(session, ticket.id, lock=True)
    previous = None
    if ex is None:
        ex_ticket = await T.raise_child(session, ft, "exception", reason=f"three-way match failed: {kind}")
        ex = ExceptionCase(ex_ticket_id=ex_ticket.id, ft_ticket_id=ft.id, rt_ticket_id=ticket.id, po_id=po.id,
                           kind=kind, first_match_id=result.id, last_match_id=result.id)
        session.add(ex)
        await session.flush()
        await T.add_note(session, ex_ticket, "work",
                         f"Exception for {ticket.ticket_number} ({po.po_number}): {KIND_TEXT[kind]}. Differences: "
                         + "; ".join(lines) + ".", author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        await T.add_note(session, ft, "work", f"Exception {ex_ticket.ticket_number} raised: {KIND_TEXT[kind]}.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        await T.add_note(session, ticket, "customer", CUSTOMER_NOTES[kind].format(n=ticket.ticket_number),
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.exception_raised", ticket_number=ex_ticket.ticket_number,
                rt_ticket_number=ticket.ticket_number, ft_ticket_number=ft.ticket_number, po_number=po.po_number,
                kind=kind, differences=result.differences, match_id=str(result.id),
                assigned_agent=str(ex_ticket.assigned_agent_id) if ex_ticket.assigned_agent_id else None)
        log.info("exception_raised", extra={"ticket": ex_ticket.ticket_number, "kind": kind})
    else:
        ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
        previous = ex.kind
        ex.kind, ex.last_match_id, ex.updated_at = kind, result.id, now
        change = f"{KIND_TEXT[previous]} -> {KIND_TEXT[kind]}" if previous != kind else KIND_TEXT[kind]
        await T.add_note(session, ex_ticket, "work",
                         f"Three-way match failed again (round {result.round}). Exception kind: {change}. "
                         "Differences: " + "; ".join(lines) + ".", author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        if previous != kind:        # the requester hears only when the situation changed
            await T.add_note(session, ticket, "customer", CUSTOMER_NOTES[kind].format(n=ticket.ticket_number),
                             author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.exception_updated", ticket_number=ex_ticket.ticket_number,
                rt_ticket_number=ticket.ticket_number, action="match_failed_again", previous_kind=previous, kind=kind,
                differences=result.differences, match_id=str(result.id))
        log.info("exception_updated", extra={"ticket": ex_ticket.ticket_number, "kind": kind})
    result.ex_ticket_id = ex_ticket.id
    await T.add_note(session, ticket, "work",
                     f"Three-way match failed (round {result.round}): " + "; ".join(lines)
                     + f". Exception {ex_ticket.ticket_number} ({KIND_TEXT[kind]}).",
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    if ticket.status != "pending":
        await T.set_status(session, ticket, "pending", by=T.BOT, by_type="bot", reason="three-way match failed",
                           on_behalf_of=ticket.requester_id)
    emailed = await email_vendor(session, ex, ex_ticket, ticket, po, vendor, inv, result, conf, d_lines, po_lines,
                                 identity, now)
    publish(session, "p2p.match_failed", **_event_base(ticket, ft, po, vendor, inv, result, trace),
            differences=result.differences, ex_ticket_number=ex_ticket.ticket_number, kind=kind,
            previous_kind=previous, vendor_emailed=emailed)
    log.info("match_failed", extra={"ticket": ticket.ticket_number, "kind": kind, "differences": len(lines)})


# ---------------------------------------------------------------- the vendor email (fixed template, no model)
def vendor_email(kind: str, vendor: Vendor, po: PurchaseOrder, rt: Ticket, inv: Invoice, diffs: list[dict],
                 d_lines: list, po_lines: list, basis: str = "po_qty") -> tuple[str, str]:
    """(subject, body). Lists the differences and the reference; never bank details, addresses or the requester's
    own words."""
    ref = f"{po.po_number} / {rt.ticket_number}"
    greeting = f"Dear {vendor.contact_person or vendor.name + ' team'},"
    number = inv.invoice_number or "(no number)"
    listed = [d for d in diffs if not (kind == "return" and d["field"] == "condition")]
    table = "\n".join(f"- {CHECK.difference_text(d, basis)}" for d in listed)
    unit = po_lines[0].unit if po_lines else ""
    if kind == "return":
        bad = next((d for d in diffs if d["field"] == "condition"), None)
        what = "is the wrong item" if bad and bad["received"] == "wrong_item" else "arrived damaged"
        subject = f"Return and replacement: {ref}"
        text = (f"The item delivered for purchase order {po.po_number} {what}. Please arrange to collect it and send "
                "a replacement.")
        if listed:
            text += ("\n\nYour invoice " + number + " also differs from the purchase order:\n" + table
                     + "\nPlease send a corrected invoice with the replacement.")
    elif kind == "short":
        got = sum((d.quantity_received for d in d_lines), Decimal("0"))
        ordered = sum((d.quantity_ordered for d in d_lines), Decimal("0"))
        subject = f"Missing quantity: {ref}"
        text = (f"We received {qty(got)} of {qty(ordered)} {unit} for purchase order {po.po_number}:\n{table}\n"
                f"Please send the remaining {qty(ordered - got)} {unit}, or a corrected invoice for the {qty(got)} "
                "received.")
    else:
        subject = f"Corrected invoice needed: {ref}"
        text = (f"Your invoice {number} for purchase order {po.po_number} does not match the purchase order and the "
                f"goods we received:\n{table}\nPlease send a corrected invoice.")
    body = (f"{greeting}\n\n{text}\n\nPlease reply with the reference \"{ref}\" in the subject.\n\n"
            "Regards,\nFinance team")
    return subject, body


async def email_vendor(session, ex: ExceptionCase, ex_ticket: Ticket, rt: Ticket, po: PurchaseOrder, vendor: Vendor,
                       inv: Invoice, result: MatchResult, conf, d_lines, po_lines, identity, now) -> bool:
    if not vendor.quote_email:
        await T.add_note(session, ex_ticket, "work", f"Vendor {vendor.vendor_code} has no quote email; please contact "
                                                     "the vendor yourself.", author_id=T.BOT, author_type="bot")
        return False
    subject, body = vendor_email(ex.kind, vendor, po, rt, inv, result.differences, d_lines, po_lines, result.basis)
    agent = await _agent(identity, rt)
    await MAIL.send(session, kind=f"ex_{ex.kind}", to=[], cc=[agent] if agent else [], subject=subject, body=body,
                    ticket=ex_ticket, vendor=vendor)
    ex.vendor_emailed_at = now
    return True


# ---------------------------------------------------------------- close an exception (shared)
async def close_exception(session: AsyncSession, ex: ExceptionCase, *, resolution: str, by: str, reason: str | None,
                          now: datetime, note: str, match_passed: bool, **event) -> Ticket:
    ex_ticket = await session.scalar(select(Ticket).where(Ticket.id == ex.ex_ticket_id).with_for_update()
                                     .execution_options(populate_existing=True))
    ex.status, ex.resolution, ex.resolved_by, ex.resolved_at, ex.reason, ex.updated_at = (
        "resolved", resolution, by, now, reason, now)
    await T.add_note(session, ex_ticket, "work", note, author_id=by, author_type="bot" if by == T.BOT else "person")
    await T.set_status(session, ex_ticket, "closed", by=by, by_type="bot" if by == T.BOT else "person",
                       reason=resolution.replace("_", " "))
    rt = await session.get(Ticket, ex.rt_ticket_id)
    publish(session, "p2p.exception_resolved", ticket_number=ex_ticket.ticket_number,
            rt_ticket_number=rt.ticket_number, kind=ex.kind, resolution=resolution, match_passed=match_passed,
            reason=F.mask_text(reason) if reason else None, by=by, **event)
    log.info("exception_resolved", extra={"ticket": ex_ticket.ticket_number, "resolution": resolution})
    return ex_ticket


# ---------------------------------------------------------------- worker: the p0013 catch-up
async def run_one(session: AsyncSession, reminder_id: int, now: datetime, settings: Settings,
                  identity: IdentityClient | None = None) -> int:
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == reminder.po_id).with_for_update()
                              .execution_options(populate_existing=True))
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id).with_for_update()
                                  .execution_options(populate_existing=True))
    result = await maybe_run(session, ticket, po, trigger="catch_up", settings=settings, identity=identity, now=now)
    reminder.status, reminder.done_at = "done", now
    log.info("match_catch_up", extra={"ticket": ticket.ticket_number, "ran": result is not None})
    await session.flush()
    return 1


async def catch_up(session: AsyncSession, *, now: datetime | None = None, settings: Settings | None = None,
                   identity: IdentityClient | None = None, limit: int | None = None,
                   only: list[uuid.UUID] | None = None) -> int:
    """Every worker tick: an open RT whose LATEST delivery answer was never matched (a trigger that was missed, e.g.
    the p0013 upgrade, or a timer cancelled by an old worker) is matched now. Idempotent (maybe_run).
    At most MATCH_CATCH_UP_BATCH tickets per tick. Lock order PO -> ticket (maybe_run only reads the invoice), both
    with SKIP LOCKED: a ticket another transaction is working on is left for that transaction (it runs the match
    itself) or for the next tick. A ticket that cannot be matched yet (invoice needs review, second invoice not set
    aside) writes NOTHING: maybe_run returns before any note, event, email, ticket or result. One commit per ticket,
    so one failure does not undo the others. Returns how many new results were stored."""
    from sqlalchemy import exists, func
    from ff_observability.request_id import new_request_id, set_request_id
    settings, now = settings or get_settings(), now or _now()
    limit = limit or settings.match_catch_up_batch
    latest_round = (select(func.max(DeliveryRound.round)).where(DeliveryRound.ticket_id == Ticket.id)
                    .correlate(Ticket).scalar_subquery())
    query = (select(Ticket.id, DeliveryConfirmation.po_id)
             .join(DeliveryConfirmation, DeliveryConfirmation.ticket_id == Ticket.id)
             .where(Ticket.ticket_type == "rt", Ticket.status.not_in(T.CLOSED),
                    DeliveryConfirmation.round == latest_round,
                    ~exists().where(MatchResult.confirmation_id == DeliveryConfirmation.id))
             .order_by(Ticket.created_at).limit(limit))
    if only is not None:                       # tests: never touch the dev database's own tickets
        query = query.where(Ticket.id.in_(only))
    rows = (await session.execute(query)).all()
    await session.commit()
    ran = 0
    for ticket_id, po_id in rows:
        set_request_id(new_request_id())
        try:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == po_id)
                                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket_id)
                                          .with_for_update(skip_locked=True)
                                          .execution_options(populate_existing=True)) if po is not None else None
            if po is None or ticket is None:          # busy elsewhere: never wait in the sweep
                await session.rollback()
                log.info("match_catch_up_skipped", extra={"ticket_id": str(ticket_id), "reason": "locked"})
                continue
            result = await maybe_run(session, ticket, po, trigger="catch_up", settings=settings, identity=identity,
                                     now=now)
            await session.commit()
            ran += 1 if result is not None and result.trigger == "catch_up" else 0
        except Exception:
            await session.rollback()
            log.exception("match_catch_up_failed", extra={"ticket_id": str(ticket_id)})
    return ran


# ---------------------------------------------------------------- views (finance agents only)
def _iso(value) -> str | None:
    return value.isoformat() if value else None


async def waiting_reason(session: AsyncSession, rt: Ticket, po: PurchaseOrder) -> str | None:
    """Why the match has not run yet for the current invoice and round (None when it can run or has run)."""
    inv = await current_invoice(session, po.id)
    if inv is None:
        return "no_invoice"
    if inv.status != "complete":
        return "invoice_needs_review"
    if await blocking_invoices(session, po.id):
        return "second_invoice"
    rnd = await current_round(session, rt.id)
    if rnd is None or await round_confirmation(session, rt.id, rnd.round) is None:
        return "delivery_not_confirmed"
    return None


async def _table(session: AsyncSession, result: MatchResult) -> list[dict]:
    """PO / invoice / received per value, with ok False on every difference (the red rows of the Match panel)."""
    po_lines = (await session.scalars(select(PoLine).where(PoLine.po_id == result.po_id).order_by(PoLine.line_no))).all()
    inv_lines = {l.line_no: l for l in (await session.scalars(select(InvoiceLine).where(
        InvoiceLine.invoice_id == result.invoice_id))).all()}
    d_lines = {l.line_no: l for l in (await session.scalars(select(DeliveryLine).where(
        DeliveryLine.confirmation_id == result.confirmation_id))).all()}
    inv = await session.get(Invoice, result.invoice_id)
    bad = {(d.get("line_no"), d["field"]) for d in result.differences}
    t = CHECK._text
    rows = []
    for line in po_lines:
        i, d = inv_lines.get(line.line_no), d_lines.get(line.line_no)
        n = line.line_no
        received_basis = result.basis == "received_qty" and d is not None
        rows += [
            {"line_no": n, "field": "quantity", "label": "Quantity", "po": t(line.quantity),
             "invoice": t(i.quantity) if i else None, "received": t(d.quantity_received) if d else None,
             # after "Close undelivered quantity" the match expects the quantity received (PO and closed shown)
             "expected": t(d.quantity_received) if received_basis else None,
             "closed": t(line.quantity - d.quantity_received) if received_basis else None,
             "ok": (n, "quantity") not in bad and (n, "quantity_received") not in bad and (n, "line_missing") not in bad},
            {"line_no": n, "field": "unit_price", "label": "Unit price (excl. GST)", "po": t(line.unit_price),
             "invoice": t(i.unit_price) if i else None, "received": None, "ok": (n, "unit_price") not in bad},
            {"line_no": n, "field": "gst_percent", "label": "GST %", "po": t(line.gst_percent),
             "invoice": t(i.gst_percent) if i else None, "received": None, "ok": (n, "gst_percent") not in bad},
            {"line_no": n, "field": "condition", "label": "Condition", "po": "ok", "invoice": None,
             "received": d.condition if d else None, "ok": (n, "condition") not in bad},
        ]
    for diff in result.differences:
        if diff["field"] == "line_not_on_po":
            rows.append({"line_no": diff["line_no"], "field": "line_not_on_po", "label": "Invoice line not on the PO",
                         "po": None, "invoice": diff["invoice"], "received": None, "ok": False})
    total = next((d for d in result.differences if d["field"] == "grand_total"), None)
    received = {k: v.quantity_received for k, v in d_lines.items()}
    expected = t(CHECK.expected_total(list(po_lines), received, result.basis))
    rows.append({"line_no": None, "field": "grand_total", "label": "Grand total (incl. GST)",
                 "po": t(CHECK.expected_total(list(po_lines), received, "po_qty")),
                 "expected": expected if result.basis == "received_qty" else None,
                 "invoice": t(inv.grand_total) if inv.grand_total is not None else None, "received": None,
                 "ok": total is None})
    return rows


async def _result_view(session: AsyncSession, r: MatchResult, *, table: bool) -> dict:
    inv = await session.get(Invoice, r.invoice_id)
    ex = await session.get(Ticket, r.ex_ticket_id) if r.ex_ticket_id else None
    view = {"match_id": str(r.id), "round": r.round, "passed": r.passed, "basis": r.basis,
            "tolerance_inr": CHECK.plain(CHECK._money(r.tolerance_inr)), "trigger": r.trigger,
            "created_at": _iso(r.created_at),
            "invoice_id": str(r.invoice_id), "invoice_number": inv.invoice_number if inv else None,
            "ex_ticket_number": ex.ticket_number if ex else None, "differences": r.differences,
            "difference_text": [CHECK.difference_text(d, r.basis) for d in r.differences]}
    if table:
        view["rows"] = await _table(session, r)
    return view


async def match_view(session: AsyncSession, rt: Ticket) -> dict | None:
    """The Match panel of an RT (finance agents): the latest result with its table, the earlier runs, linked FT/EX,
    and why it waits when it has not run."""
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == rt.id))
    if po is None:
        return None
    results = (await session.scalars(select(MatchResult).where(MatchResult.ticket_id == rt.id)
                                     .order_by(MatchResult.created_at.desc()))).all()
    has_invoice = await session.scalar(select(Invoice.id).where(Invoice.po_id == po.id).limit(1))
    if not results and not has_invoice:
        return None
    ft = await finance_ticket(session, rt)
    ex = await open_exception(session, rt.id)
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id) if ex else None
    return {"latest": await _result_view(session, results[0], table=True) if results else None,
            "earlier": [await _result_view(session, r, table=False) for r in results[1:]],
            "waiting": None if rt.status in T.CLOSED else await waiting_reason(session, rt, po),
            "ft_ticket_number": ft.ticket_number if ft else None,
            "open_exception": {"ticket_number": ex_ticket.ticket_number, "kind": ex.kind} if ex else None}


async def exception_view(session: AsyncSession, ex_ticket: Ticket, agent_id: uuid.UUID | None) -> dict | None:
    ex = await session.scalar(select(ExceptionCase).where(ExceptionCase.ex_ticket_id == ex_ticket.id))
    if ex is None:
        return None
    rt = await session.get(Ticket, ex.rt_ticket_id)
    ft = await session.get(Ticket, ex.ft_ticket_id)
    po = await session.get(PurchaseOrder, ex.po_id)
    last = await session.get(MatchResult, ex.last_match_id)
    rnd = await current_round(session, rt.id)
    conf = await round_confirmation(session, rt.id, rnd.round) if rnd else None
    emails = (await session.scalars(select(EmailMessage).where(EmailMessage.ticket_id == ex_ticket.id)
                                    .order_by(EmailMessage.created_at))).all()
    runs = (await session.scalars(select(MatchResult).where(MatchResult.ex_ticket_id == ex_ticket.id)
                                  .order_by(MatchResult.created_at))).all()
    is_open = ex.status == "open" and rt.status not in T.CLOSED
    mine = is_open and agent_id is not None and rt.assigned_agent_id == agent_id
    answered = conf is not None
    return {"kind": ex.kind, "kind_text": KIND_TEXT[ex.kind], "status": ex.status, "resolution": ex.resolution,
            "reason": ex.reason, "resolved_by": ex.resolved_by, "resolved_at": _iso(ex.resolved_at),
            "rt_ticket_number": rt.ticket_number, "ft_ticket_number": ft.ticket_number, "po_number": po.po_number,
            "last_match": await _result_view(session, last, table=True),
            "runs": [await _result_view(session, r, table=False) for r in runs],   # every failed run, oldest first
            "vendor_emailed_at": _iso(ex.vendor_emailed_at), "returned_on": _iso(ex.returned_on),
            "return_note": ex.return_note, "rest_expected": ex.rest_expected,
            "undelivered_closed_qty": qty(ex.undelivered_closed_qty) if ex.undelivered_closed_qty is not None else None,
            "undelivered_reason": ex.undelivered_reason, "round": rnd.round if rnd else None,
            "waiting_for_requester": is_open and not answered,
            "emails": [{"kind": e.kind, "subject": e.subject, "created_at": _iso(e.created_at)} for e in emails],
            "is_assigned_agent": mine,
            "actions": {"resolve": mine, "email_vendor": mine,
                        "record_return": mine and ex.kind == "return" and ex.returned_on is None,
                        "delivered": mine and ex.kind in ("return", "short") and answered,
                        "rest_coming": mine and ex.kind == "short" and not ex.rest_expected,
                        "close_undelivered": mine and ex.kind == "short" and answered
                        and conf.outcome == "short_quantity" and ex.undelivered_closed_qty is None}}


async def finance_view(session: AsyncSession, ft: Ticket) -> dict:
    """The FT ticket (finance agents): what Phase 4 pays. match_passed False = closed by an agent decision."""
    rt = await session.scalar(select(Ticket).join(TicketLink, TicketLink.parent_ticket_id == Ticket.id)
                              .where(TicketLink.child_ticket_id == ft.id))
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == rt.id)) if rt else None
    inv = await current_invoice(session, po.id) if po else None
    latest = await session.scalar(select(MatchResult).where(MatchResult.ticket_id == rt.id)
                                  .order_by(MatchResult.created_at.desc()).limit(1)) if rt else None
    cases = (await session.scalars(select(ExceptionCase).where(ExceptionCase.ft_ticket_id == ft.id)
                                   .order_by(ExceptionCase.created_at))).all()
    decided = next((c for c in reversed(cases) if c.resolution == "agent_resolved"), None)
    numbers = {t.id: t.ticket_number for t in (await session.scalars(select(Ticket).where(
        Ticket.id.in_([c.ex_ticket_id for c in cases])))).all()} if cases else {}
    return {"rt_ticket_number": rt.ticket_number if rt else None, "rt_status": rt.status if rt else None,
            "po_number": po.po_number if po else None, "invoice_id": str(inv.id) if inv else None,
            "invoice_number": inv.invoice_number if inv else None,
            "grand_total": CHECK.plain(inv.grand_total) if inv and inv.grand_total is not None else None,
            "due_date": _iso(inv.due_date) if inv else None,
            "match_passed": bool(latest and latest.passed),
            "ready_for_payment": bool(rt and rt.status == "closed" and (latest and latest.passed or decided)),
            "closed_by_agent_decision": decided is not None, "decision_reason": decided.reason if decided else None,
            "exceptions": [{"ticket_number": numbers.get(c.ex_ticket_id), "kind": c.kind, "status": c.status,
                            "resolution": c.resolution} for c in cases]}


async def attention(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    """exception_open on the RT and its open EX; return_pending while a return EX has no return recorded."""
    if not ids:
        return {}
    out: dict[uuid.UUID, set[str]] = {}
    rows = (await session.scalars(select(ExceptionCase).where(
        ExceptionCase.status == "open",
        (ExceptionCase.rt_ticket_id.in_(ids)) | (ExceptionCase.ex_ticket_id.in_(ids))))).all()
    for ex in rows:
        flags = {"exception_open"} | ({"return_pending"} if ex.kind == "return" and ex.returned_on is None else set())
        for ticket_id in (ex.rt_ticket_id, ex.ex_ticket_id):
            if ticket_id in ids:
                out.setdefault(ticket_id, set()).update(flags)
    return out


async def requester_state(session: AsyncSession, tickets: list[Ticket]) -> dict[uuid.UUID, str]:
    """Plain words for My requests (no amounts, no vendor): matched_closed | closed | vendor_correcting |
    short_waiting | return_replace."""
    ids = [t.id for t in tickets]
    if not ids:
        return {}
    out = {}
    latest: dict[uuid.UUID, MatchResult] = {}
    for r in (await session.scalars(select(MatchResult).where(MatchResult.ticket_id.in_(ids))
                                    .order_by(MatchResult.created_at))).all():
        latest[r.ticket_id] = r
    open_cases = {c.rt_ticket_id: c for c in (await session.scalars(select(ExceptionCase).where(
        ExceptionCase.rt_ticket_id.in_(ids), ExceptionCase.status == "open"))).all()}
    decided = set((await session.scalars(select(ExceptionCase.rt_ticket_id).where(
        ExceptionCase.rt_ticket_id.in_(ids), ExceptionCase.resolution == "agent_resolved"))).all())
    words = {"mismatch": "vendor_correcting", "short": "short_waiting", "return": "return_replace"}
    for t in tickets:
        if t.id in open_cases:
            out[t.id] = words[open_cases[t.id].kind]
        elif t.status == "closed" and t.id in latest and latest[t.id].passed:
            out[t.id] = "matched_closed"
        elif t.status == "closed" and t.id in decided:
            out[t.id] = "closed"
    return out
