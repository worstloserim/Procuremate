"""Supervisor, stages 11 and 12: payment and close (docs/P2P_DESIGN.md section 4 stages 11-12, sections 6, 7, 9, 10,
12, 13; Batch P4.1, owner decisions 29 Nov). The bot never pays: the finance agent pays in the bank or ERP and
RECORDS the payment here. Every amount is plain code (check.payable), no AI.

  payable_for()   gross = the current invoice's grand total; late penalty = min(rate x days late, cap) % of the
                  invoice TAXABLE value (D1), rounded to the rupee; days late = received date of the round that closed
                  the RT - Deliver by - grace days; minus waivers and the agent's other deductions (TDS, credit note;
                  no TDS calculation); net never below 0.
  schedule()      when the FT becomes ready for payment (match passed, or closed by agent decision): the penalty is
                  worked out (p2p.penalty_calculated, FT work note) and two timers are set on the FT: a reminder
                  PAYMENT_REMINDER_DAYS_BEFORE (3) days before the due date and one overdue alert at the start of the
                  day AFTER the due date (IST; the due date is the last day to pay). P2P time / TIME_SCALE. No email
                  here: the match_passed email already said "please pay on <due date>".
  waive() / add_deduction() / withdraw()   the assigned agent, with a reason, before the payment.
  record()        the assigned agent (never the RT's requester) records paid on, amount, UTR and a note. In ONE
                  transaction: the payment row (one live payment per FT: partial unique index), timers cancelled, the
                  budget (committed released in full, spent += taxable - penalty deducted; deductions do not change
                  spent), the FT closed with a work note, an RT work note (finance only), the vendor rating, the
                  outbox events and the decision trace.
  reverse()       the assigned agent, with a reason: the payment is marked reversed (amounts unchanged), the budget
                  effect is undone exactly, the FT reopens, the rating is recomputed and the timers are set again.
Lock order: purchase order -> RT -> FT -> budget row (-> vendor row for the rating). Nothing here commits.
No bank account number, address or email address in any row, event or log (section 12).
"""
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.masterdata import service as S
from app.models import (DeliveryConfirmation, ExceptionCase, Invoice, MatchResult, Payment, PaymentAdjustment, Project,
                        PurchaseOrder, Reminder, Ticket, TicketLink, Vendor, VendorRating)
from app.settings import Settings, get_settings
from app.supervisor import match as MATCH
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.payments")

KINDS = ("payment_reminder", "payment_overdue")
MAX_TEXT = 500
ZERO = Decimal("0.00")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _text(value: str | None, what: str = "a reason") -> str:
    value = " ".join((value or "").split())
    if not value:
        raise PurchaseError(422, "reason_required", f"Give {what}.")
    if len(value) > MAX_TEXT:
        raise PurchaseError(422, "reason_too_long", f"At most {MAX_TEXT} characters.")
    return value


def _amount(value, field: str = "amount") -> Decimal:
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise PurchaseError(422, "invalid_amount", f"{field}: give an amount in rupees, e.g. 1500 or 1500.50.") \
            from None
    if not amount.is_finite() or amount != amount.quantize(CHECK.CENT):
        raise PurchaseError(422, "invalid_amount", f"{field}: at most 2 decimals.")
    return amount.quantize(CHECK.CENT)        # "176000" and "176000.00" are the same amount


# ---------------------------------------------------------------- what the FT pays
@dataclass
class Ctx:
    ft: Ticket
    rt: Ticket | None
    po: PurchaseOrder | None
    invoice: Invoice | None
    received: date | None          # the received date of the round that closed the RT
    match_passed: bool
    decided: bool                  # closed by an agent decision (match not passed)

    @property
    def ready(self) -> bool:
        return bool(self.rt is not None and self.rt.status == "closed" and self.po is not None
                    and self.invoice is not None and self.invoice.grand_total is not None
                    and self.invoice.taxable_total is not None and self.received is not None
                    and (self.match_passed or self.decided))


async def rt_of(session: AsyncSession, ft: Ticket, *, lock: bool = False) -> Ticket | None:
    query = (select(Ticket).join(TicketLink, TicketLink.parent_ticket_id == Ticket.id)
             .where(TicketLink.child_ticket_id == ft.id, TicketLink.link_type == "finance_tracking"))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def context(session: AsyncSession, ft: Ticket, rt: Ticket | None = None,
                  po: PurchaseOrder | None = None) -> Ctx:
    rt = rt or await rt_of(session, ft)
    if po is None and rt is not None:
        po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == rt.id))
    inv = await MATCH.current_invoice(session, po.id) if po else None
    received, passed, decided = None, False, False
    if rt is not None:
        latest = await session.scalar(select(MatchResult).where(MatchResult.ticket_id == rt.id)
                                      .order_by(MatchResult.created_at.desc()).limit(1))
        passed = bool(latest and latest.passed)
        decided = bool(await session.scalar(select(ExceptionCase.id).where(
            ExceptionCase.rt_ticket_id == rt.id, ExceptionCase.resolution == "agent_resolved").limit(1)))
        if passed:          # the confirmation of the passed run closed the RT
            conf = await session.get(DeliveryConfirmation, latest.confirmation_id)
        else:               # closed by an agent decision: the latest round's answer
            rnd = await MATCH.current_round(session, rt.id)
            conf = await MATCH.round_confirmation(session, rt.id, rnd.round) if rnd else None
        received = conf.received_date if conf else None
    return Ctx(ft=ft, rt=rt, po=po, invoice=inv, received=received, match_passed=passed, decided=decided and not passed)


async def adjustments(session: AsyncSession, ft: Ticket) -> list[PaymentAdjustment]:
    return list((await session.scalars(select(PaymentAdjustment).where(PaymentAdjustment.ft_ticket_id == ft.id)
                                       .order_by(PaymentAdjustment.id))).all())


def _active(adj: list[PaymentAdjustment], kind: str) -> list[PaymentAdjustment]:
    return [a for a in adj if a.kind == kind and a.status == "active"]


def payable_for(ctx: Ctx, adj: list[PaymentAdjustment]) -> CHECK.Payable:
    po, inv = ctx.po, ctx.invoice
    days = CHECK.days_late(ctx.received, po.deliver_by, po.grace_days)
    return CHECK.payable(gross=inv.grand_total, taxable=inv.taxable_total, rate=po.penalty_pct_per_day,
                         cap_pct=po.max_penalty_pct, days=days,
                         waived=sum((a.amount for a in _active(adj, "penalty_waiver")), ZERO),
                         deductions=sum((a.amount for a in _active(adj, "deduction")), ZERO))


async def live_payment(session: AsyncSession, ft: Ticket) -> Payment | None:
    return await session.scalar(select(Payment).where(Payment.ft_ticket_id == ft.id, Payment.status == "recorded"))


def payable_text(p: CHECK.Payable) -> str:
    """Gross, penalty (days, rate, cap), waivers, deductions and net in one line (work notes, emails)."""
    parts = [f"Gross {CHECK.inr(p.gross)} (invoice incl. GST)"]
    if p.penalty > 0:
        parts.append(f"late penalty {CHECK.inr(p.penalty)} ({p.days_late} days x {CHECK.plain(p.rate)}%/day, "
                     f"max {CHECK.plain(p.cap_pct)}%, on {CHECK.inr(p.taxable)} excl. GST)")
        if p.waived > 0:
            parts.append(f"waived {CHECK.inr(p.waived)}")
    else:
        parts.append("no late penalty")
    if p.deductions > 0:
        parts.append(f"other deductions {CHECK.inr(p.deductions)}")
    return ", ".join(parts) + f". Net payable {CHECK.inr(p.net)}."


# ---------------------------------------------------------------- timers
def _ist_start(day: date) -> datetime:
    from app.supervisor.purchase_order import IST
    return datetime.combine(day, time(0, 0), tzinfo=IST)


def _scaled(target: datetime, now: datetime, settings: Settings) -> datetime:
    """A calendar moment as a P2P timer: the wait until it, divided by TIME_SCALE (never in the past)."""
    wait = max(target - now, timedelta(0))
    return now + wait / settings.time_scale


async def _cancel_timers(session: AsyncSession, ft: Ticket, now: datetime) -> int:
    result = await session.execute(update(Reminder).where(Reminder.ticket_id == ft.id, Reminder.status == "due",
                                                          Reminder.kind.in_(KINDS))
                                   .values(status="cancelled", done_at=now))
    return result.rowcount or 0


async def schedule(session: AsyncSession, ft: Ticket, *, now: datetime | None = None,
                   settings: Settings | None = None, ctx: Ctx | None = None, trigger: str = "ready") -> bool:
    """The FT is ready for payment: work out the penalty and set the two payment timers (once: nothing happens
    while due payment timers exist). False when the FT is not ready (nothing written)."""
    settings, now = settings or get_settings(), now or _now()
    ctx = ctx or await context(session, ft)
    if not ctx.ready or ft.status in T.CLOSED:
        return False
    already = await session.scalar(select(Reminder.id).where(Reminder.ticket_id == ft.id, Reminder.status == "due",
                                                             Reminder.kind.in_(KINDS)).limit(1))
    if already:
        return False
    p = payable_for(ctx, await adjustments(session, ft))
    due = ctx.invoice.due_date
    if due is None:
        await T.add_note(session, ft, "work", "Ready for payment, but the invoice has no due date: set the payment "
                                              "days on the invoice. " + payable_text(p),
                         author_id=T.BOT, author_type="bot", on_behalf_of=ft.requester_id)
        log.info("payment_not_scheduled", extra={"ticket": ft.ticket_number, "reason": "no_due_date"})
        return False
    remind_at = _scaled(_ist_start(due - timedelta(days=settings.payment_reminder_days_before)), now, settings)
    overdue_at = _scaled(_ist_start(due + timedelta(days=1)), now, settings)
    session.add_all([Reminder(kind="payment_reminder", ticket_id=ft.id, po_id=ctx.po.id, seq=1, due_at=remind_at),
                     Reminder(kind="payment_overdue", ticket_id=ft.id, po_id=ctx.po.id, seq=1, due_at=overdue_at)])
    late = f"Delivered {CHECK.days_late(ctx.received, ctx.po.deliver_by, 0)} days after Deliver by" \
        if ctx.received > ctx.po.deliver_by else "Delivered on time"
    await T.add_note(session, ft, "work",
                     f"Payable for {ctx.rt.ticket_number} ({ctx.po.po_number}): {payable_text(p)} {late} "
                     f"(received {MATCH.day(ctx.received)}, Deliver by {MATCH.day(ctx.po.deliver_by)}, "
                     f"{ctx.po.grace_days} grace days). Pay by {MATCH.day(due)}."
                     + ("" if ctx.match_passed else " Match not passed: add a deduction or a note when recording."),
                     author_id=T.BOT, author_type="bot", on_behalf_of=ft.requester_id)
    vendor = await session.get(Vendor, ctx.po.vendor_id)
    publish(session, "p2p.penalty_calculated", ticket_number=ft.ticket_number, rt_ticket_number=ctx.rt.ticket_number,
            po_number=ctx.po.po_number, vendor_code=vendor.vendor_code, received_date=ctx.received.isoformat(),
            deliver_by=ctx.po.deliver_by.isoformat(), grace_days=ctx.po.grace_days, days_late=p.days_late,
            rate_pct_per_day=str(p.rate), cap_pct=str(p.cap_pct), base="invoice_taxable", taxable=str(p.taxable),
            penalty=str(p.penalty), gross=str(p.gross), net=str(p.net), due_date=due.isoformat(),
            match_passed=ctx.match_passed, trigger=trigger, reminder_at=remind_at.isoformat(),
            overdue_at=overdue_at.isoformat())
    log.info("penalty_calculated", extra={"ticket": ft.ticket_number, "days_late": p.days_late})
    await session.flush()
    return True


async def run_one(session: AsyncSession, reminder_id: int, now: datetime, settings: Settings,
                  identity: IdentityClient | None = None) -> int:
    """payment_reminder (3 days before) and payment_overdue (the day after the due date): one email to the agent
    and a work note each. Nothing once the FT is paid or closed."""
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    ft = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id).with_for_update()
                              .execution_options(populate_existing=True))
    if ft.status in T.CLOSED or await live_payment(session, ft) is not None:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ft.ticket_number, reason="paid or closed")
        return 0
    ctx = await context(session, ft)
    if not ctx.ready:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ft.ticket_number, reason="not ready for payment")
        return 0
    p = payable_for(ctx, await adjustments(session, ft))
    due = ctx.invoice.due_date if ctx.invoice else None
    due_text = MATCH.day(due) if due else "the due date"
    if reminder.kind == "payment_reminder":
        subject = f"{ft.ticket_number}: payment due on {due_text}"
        text = f"Payment for {ctx.rt.ticket_number} ({ctx.po.po_number}) is due on {due_text}. {payable_text(p)}"
        event, what = "p2p.payment_reminder_sent", "payment_reminder_sent"
    else:
        subject = f"{ft.ticket_number}: payment overdue (was due on {due_text})"
        text = (f"Payment for {ctx.rt.ticket_number} ({ctx.po.po_number}) was due on {due_text} and is not recorded. "
                f"{payable_text(p)} Please pay and record it on {ft.ticket_number}.")
        event, what = "p2p.payment_overdue_sent", "payment_overdue_sent"
    await T.add_note(session, ft, "work", text, author_id=T.BOT, author_type="bot", on_behalf_of=ft.requester_id)
    agent = await MATCH._agent(identity, ft)
    if agent:
        await MAIL.send(session, kind=reminder.kind, to=[agent], subject=subject,
                        body=text + f" Record the payment on {ft.ticket_number}.", ticket=ft)
    reminder.status, reminder.done_at = "done", now
    publish(session, event, ticket_number=ft.ticket_number, rt_ticket_number=ctx.rt.ticket_number,
            due_date=_iso(due), net=str(p.net), agent_emailed=agent is not None)
    log.info(what, extra={"ticket": ft.ticket_number})
    await session.flush()
    return 1


async def catch_up(session: AsyncSession, *, now: datetime | None = None, settings: Settings | None = None,
                   limit: int | None = None, only: list[uuid.UUID] | None = None) -> int:
    """Every worker tick: an open FT whose RT is closed and that never had payment timers gets them now (FTs that
    were ready before P4.1, or a missed trigger). Idempotent; an FT that is not ready writes nothing. One commit per
    FT; a locked FT is left for the next tick."""
    from sqlalchemy import exists
    from sqlalchemy.orm import aliased
    from ff_observability.request_id import new_request_id, set_request_id
    settings, now = settings or get_settings(), now or _now()
    limit = limit or settings.payment_catch_up_batch
    rt = aliased(Ticket)
    query = (select(Ticket.id).join(TicketLink, TicketLink.child_ticket_id == Ticket.id)
             .join(rt, rt.id == TicketLink.parent_ticket_id)
             .where(Ticket.ticket_type == "finance_tracking", Ticket.status.not_in(T.CLOSED), rt.status == "closed",
                    ~exists().where(Reminder.ticket_id == Ticket.id, Reminder.kind.in_(KINDS)),
                    ~exists().where(Payment.ft_ticket_id == Ticket.id, Payment.status == "recorded"))
             .order_by(Ticket.created_at).limit(limit))
    if only is not None:                       # tests: never touch the dev database's own tickets
        query = query.where(Ticket.id.in_(only))
    ids = (await session.execute(query)).scalars().all()
    await session.commit()
    done = 0
    for ft_id in ids:
        set_request_id(new_request_id())
        try:
            ft = await session.scalar(select(Ticket).where(Ticket.id == ft_id).with_for_update(skip_locked=True)
                                      .execution_options(populate_existing=True))
            if ft is None:
                await session.rollback()
                continue
            done += 1 if await schedule(session, ft, now=now, settings=settings, trigger="catch_up") else 0
            await session.commit()
        except Exception:
            await session.rollback()
            log.exception("payment_catch_up_failed", extra={"ticket_id": str(ft_id)})
    return done


# ---------------------------------------------------------------- load (assigned agent only)
async def _load(session: AsyncSession, agent_id: uuid.UUID, number: str) -> Ctx:
    """Lock order purchase order -> RT -> FT. The FT's assigned agent only, never the RT's requester."""
    from app.tickets import views as V
    ft = await V.get_ticket(session, number)
    if ft.ticket_type != "finance_tracking":
        raise PurchaseError(404, "ft_not_found", f"{ft.ticket_number} is not a finance tracking ticket.")
    rt = await rt_of(session, ft)
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == rt.id).with_for_update()
                              .execution_options(populate_existing=True)) if rt else None
    rt = await rt_of(session, ft, lock=True)
    ft = await V.get_ticket(session, number, lock=True)
    if ft.assigned_agent_id != agent_id:
        raise PurchaseError(403, "not_assigned_agent", f"Only the finance agent assigned to {ft.ticket_number} can "
                                                       "do this.")
    if rt is not None and rt.requester_id == agent_id:
        raise PurchaseError(422, "is_requester", "A finance agent cannot pay their own purchase request.")
    return await context(session, ft, rt, po)


def _open_and_ready(ctx: Ctx) -> None:
    if ctx.ft.status == "cancelled":
        raise PurchaseError(409, "ft_cancelled", f"{ctx.ft.ticket_number} is cancelled: nothing to pay.")
    if ctx.ft.status in T.CLOSED:
        raise PurchaseError(409, "already_paid", f"{ctx.ft.ticket_number} is already paid and closed.")
    if not ctx.ready:
        raise PurchaseError(409, "not_ready", f"{ctx.ft.ticket_number} is not ready for payment yet (the match has "
                                              "not passed and no agent decision closed the request).")


async def _no_live_payment(session: AsyncSession, ctx: Ctx) -> None:
    if await live_payment(session, ctx.ft) is not None:
        raise PurchaseError(409, "already_paid", f"{ctx.ft.ticket_number} already has a recorded payment.")


def _links(ctx: Ctx, vendor: Vendor, project: Project) -> list[tuple[str, str]]:
    return [("ticket", ctx.ft.ticket_number), ("ticket", ctx.rt.ticket_number), ("vendor", vendor.vendor_code),
            ("project", project.project_code)]


# ---------------------------------------------------------------- adjustments
async def waive(session: AsyncSession, agent_id: uuid.UUID, number: str, amount, reason: str,
                *, now: datetime | None = None) -> dict:
    reason, amount = _text(reason), _amount(amount)
    now = now or _now()
    ctx = await _load(session, agent_id, number)
    _open_and_ready(ctx)
    await _no_live_payment(session, ctx)
    adj = await adjustments(session, ctx.ft)
    p = payable_for(ctx, adj)
    if p.penalty <= 0:
        raise PurchaseError(409, "no_penalty", "There is no late penalty to waive.")
    left = p.penalty - p.waived
    if amount <= 0 or amount > left:
        raise PurchaseError(422, "invalid_amount", f"Waive between ₹0.01 and {CHECK.inr(left)} (the penalty not "
                                                   "waived yet).")
    vendor = await session.get(Vendor, ctx.po.vendor_id)
    project = await session.get(Project, ctx.po.project_id)
    trace = await record_trace(
        session, kind="penalty_waived", trigger="agent_request",
        context={"ticket": ctx.ft.ticket_number, "po_number": ctx.po.po_number, "days_late": p.days_late,
                 "penalty": str(p.penalty), "already_waived": str(p.waived)},
        proposal={"action": "waive_penalty", "amount": str(amount)},
        resolution={"waived": str(amount), "reason": F.mask_text(reason), "full": amount == left},
        decided_by=str(agent_id), decided_by_type="person", links=_links(ctx, vendor, project))
    row = PaymentAdjustment(ft_ticket_id=ctx.ft.id, kind="penalty_waiver", amount=amount, reason=reason,
                            created_by=str(agent_id), created_at=now, trace_id=trace.id)
    session.add(row)
    await session.flush()
    after = payable_for(ctx, adj + [row])
    await T.add_note(session, ctx.ft, "work", f"Penalty waived by the finance agent: {CHECK.inr(amount)} of "
                                              f"{CHECK.inr(p.penalty)}. Reason: {reason} {payable_text(after)}",
                     author_id=str(agent_id), author_type="person", on_behalf_of=ctx.ft.requester_id)
    publish(session, "p2p.penalty_waived", ticket_number=ctx.ft.ticket_number, rt_ticket_number=ctx.rt.ticket_number,
            vendor_code=vendor.vendor_code, adjustment_id=row.id, amount=str(amount), penalty=str(p.penalty),
            waived_total=str(after.waived), net=str(after.net), reason=F.mask_text(reason), by=str(agent_id),
            trace_id=str(trace.id))
    log.info("penalty_waived", extra={"ticket": ctx.ft.ticket_number})
    return {"action": "penalty_waived", "ticket_number": ctx.ft.ticket_number, "adjustment_id": row.id,
            "net": str(after.net)}


async def add_deduction(session: AsyncSession, agent_id: uuid.UUID, number: str, amount, reason: str,
                        *, now: datetime | None = None) -> dict:
    reason, amount = _text(reason), _amount(amount)
    now = now or _now()
    ctx = await _load(session, agent_id, number)
    _open_and_ready(ctx)
    await _no_live_payment(session, ctx)
    adj = await adjustments(session, ctx.ft)
    p = payable_for(ctx, adj)
    if amount <= 0 or amount > p.net:
        raise PurchaseError(422, "invalid_amount", f"A deduction must be between ₹0.01 and {CHECK.inr(p.net)} (the "
                                                   "net payable can never go below 0).")
    row = PaymentAdjustment(ft_ticket_id=ctx.ft.id, kind="deduction", amount=amount, reason=reason,
                            created_by=str(agent_id), created_at=now)
    session.add(row)
    await session.flush()
    after = payable_for(ctx, adj + [row])
    await T.add_note(session, ctx.ft, "work", f"Deduction added by the finance agent: {CHECK.inr(amount)}. Reason: "
                                              f"{reason} {payable_text(after)}",
                     author_id=str(agent_id), author_type="person", on_behalf_of=ctx.ft.requester_id)
    publish(session, "p2p.deduction_added", ticket_number=ctx.ft.ticket_number, rt_ticket_number=ctx.rt.ticket_number,
            adjustment_id=row.id, amount=str(amount), deductions_total=str(after.deductions), net=str(after.net),
            reason=F.mask_text(reason), by=str(agent_id))
    log.info("deduction_added", extra={"ticket": ctx.ft.ticket_number})
    return {"action": "deduction_added", "ticket_number": ctx.ft.ticket_number, "adjustment_id": row.id,
            "net": str(after.net)}


async def withdraw(session: AsyncSession, agent_id: uuid.UUID, number: str, adjustment_id: int, reason: str,
                   *, now: datetime | None = None) -> dict:
    """D4: a waiver or deduction added by mistake is withdrawn (kept, marked withdrawn) before the payment."""
    reason = _text(reason)
    now = now or _now()
    ctx = await _load(session, agent_id, number)
    _open_and_ready(ctx)
    await _no_live_payment(session, ctx)
    row = await session.scalar(select(PaymentAdjustment).where(PaymentAdjustment.id == adjustment_id,
                                                               PaymentAdjustment.ft_ticket_id == ctx.ft.id)
                               .with_for_update().execution_options(populate_existing=True))
    if row is None or row.kind == "reversal":
        raise PurchaseError(404, "adjustment_not_found", "This waiver or deduction does not belong to the ticket.")
    if row.status != "active":
        raise PurchaseError(409, "already_withdrawn", "This waiver or deduction is already withdrawn.")
    row.status, row.withdrawn_by, row.withdrawn_at, row.withdrawn_reason = "withdrawn", str(agent_id), now, reason
    await session.flush()
    after = payable_for(ctx, await adjustments(session, ctx.ft))
    what = "Penalty waiver" if row.kind == "penalty_waiver" else "Deduction"
    await T.add_note(session, ctx.ft, "work", f"{what} of {CHECK.inr(row.amount)} withdrawn by the finance agent. "
                                              f"Reason: {reason} {payable_text(after)}",
                     author_id=str(agent_id), author_type="person", on_behalf_of=ctx.ft.requester_id)
    publish(session, "p2p.payment_adjustment_withdrawn", ticket_number=ctx.ft.ticket_number, adjustment_id=row.id,
            kind=row.kind, amount=str(row.amount), net=str(after.net), reason=F.mask_text(reason), by=str(agent_id))
    log.info("adjustment_withdrawn", extra={"ticket": ctx.ft.ticket_number, "kind": row.kind})
    return {"action": "adjustment_withdrawn", "ticket_number": ctx.ft.ticket_number, "net": str(after.net)}


# ---------------------------------------------------------------- record the payment
def _clean_request_id(request_id: str | None) -> str:
    return request_id if request_id and request_id != "-" else f"payment-{uuid.uuid4()}"


async def record(session: AsyncSession, agent_id: uuid.UUID, number: str, *, paid_on, amount_paid, utr: str,
                 note: str | None = None, difference_reason: str | None = None, request_id: str | None = None,
                 settings: Settings | None = None, now: datetime | None = None) -> dict:
    from app.supervisor.purchase_order import india_date
    settings, now = settings or get_settings(), now or _now()
    request_id = _clean_request_id(request_id)
    earlier = await session.scalar(select(Payment).where(Payment.request_id == request_id))
    if earlier is not None:                                   # rule 12: the same request returns the same payment
        ft = await session.get(Ticket, earlier.ft_ticket_id)
        return {"action": "unchanged", "ticket_number": ft.ticket_number, "payment": payment_view(earlier)}
    try:
        paid_day = date.fromisoformat(str(paid_on))
    except ValueError:
        raise PurchaseError(422, "invalid_date", "Paid on: a date like 2026-12-28.") from None
    amount = _amount(amount_paid, "Amount paid")
    utr = (utr or "").strip()
    if not CHECK.utr_ok(utr):
        raise PurchaseError(422, "invalid_utr", "UTR / payment reference: letters and digits only, 6 to 30.")
    note = " ".join((note or "").split()) or None
    if note and len(note) > MAX_TEXT:
        raise PurchaseError(422, "note_too_long", f"Note: at most {MAX_TEXT} characters.")
    difference_reason = " ".join((difference_reason or "").split()) or None

    ctx = await _load(session, agent_id, number)
    _open_and_ready(ctx)
    await _no_live_payment(session, ctx)
    inv, po, ft, rt = ctx.invoice, ctx.po, ctx.ft, ctx.rt
    if paid_day > india_date(now):
        raise PurchaseError(422, "invalid_date", "Paid on cannot be in the future.")
    if inv.invoice_date and paid_day < inv.invoice_date:
        raise PurchaseError(422, "invalid_date", f"Paid on cannot be before the invoice date "
                                                 f"{MATCH.day(inv.invoice_date)}.")
    adj = await adjustments(session, ft)
    p = payable_for(ctx, adj)
    if amount < 0 or amount > p.gross:
        raise PurchaseError(422, "invalid_amount", f"Amount paid cannot be more than the invoice grand total "
                                                   f"{CHECK.inr(p.gross)}.")
    differs = amount != p.net
    if differs and not difference_reason:
        raise PurchaseError(422, "difference_reason_required", f"The amount differs from the net payable "
                                                               f"{CHECK.inr(p.net)}: give a reason.")
    if not ctx.match_passed and p.deductions <= 0 and not note:
        raise PurchaseError(422, "note_required", "The match did not pass: add a deduction or a note before "
                                                  "recording the payment.")

    budget = await S.get_budget(session, po.project_id, lock=True)            # lock order: ... FT -> budget
    if budget is None:
        raise PurchaseError(409, "no_budget", "The project has no budget row (Data admin > Projects).")
    release = min(po.amount_excl_gst, budget.committed)
    spent_add = p.taxable - p.penalty_deducted
    vendor = await session.get(Vendor, po.vendor_id)
    project = await session.get(Project, po.project_id)
    trace = await record_trace(
        session, kind="payment_recorded", trigger="agent_request",
        context={"ticket": ft.ticket_number, "rt": rt.ticket_number, "po_number": po.po_number,
                 "invoice_id": str(inv.id), "match_passed": ctx.match_passed, "days_late": p.days_late,
                 "gross": str(p.gross), "penalty": str(p.penalty), "waived": str(p.waived),
                 "deductions": str(p.deductions), "net": str(p.net), "due_date": _iso(inv.due_date)},
        proposal={"pay": str(p.net)},
        resolution={"paid": str(amount), "paid_on": paid_day.isoformat(), "utr": utr, "amount_differs": differs,
                    "difference_reason": F.mask_text(difference_reason) if difference_reason else None},
        decided_by=str(agent_id), decided_by_type="person", links=_links(ctx, vendor, project))
    payment = Payment(ft_ticket_id=ft.id, rt_ticket_id=rt.id, po_id=po.id, invoice_id=inv.id, vendor_id=vendor.id,
                      project_id=project.id, request_id=request_id, status="recorded", paid_on=paid_day,
                      amount_paid=amount, utr=utr, note=note, gross=p.gross, taxable=p.taxable, days_late=p.days_late,
                      penalty_rate=p.rate, penalty_cap_pct=p.cap_pct, penalty_calculated=p.penalty,
                      penalty_waived=p.waived, penalty_deducted=p.penalty_deducted, deductions_total=p.deductions,
                      net_payable=p.net, match_passed=ctx.match_passed, amount_differs=differs,
                      difference_reason=difference_reason if differs else None, committed_released=release,
                      spent_added=spent_add, recorded_by=str(agent_id), recorded_at=now, trace_id=trace.id)
    try:
        async with session.begin_nested():       # the partial unique index is the last word: one live payment
            session.add(payment)
            await session.flush()
    except IntegrityError:
        log.info("payment_race", extra={"ticket": ft.ticket_number})
        raise PurchaseError(409, "already_paid", f"{ft.ticket_number} already has a recorded payment.") from None

    stopped = await _cancel_timers(session, ft, now)
    before = {"committed": budget.committed, "spent": budget.spent}
    budget.committed = budget.committed - release
    budget.spent = budget.spent + spent_add
    available = budget.amount - budget.spent - budget.committed
    lines = [f"Payment recorded by the finance agent: {CHECK.inr(amount)} paid on {MATCH.day(paid_day)}, UTR {utr}.",
             payable_text(p)]
    for a in _active(adj, "penalty_waiver"):
        lines.append(f"Waiver {CHECK.inr(a.amount)}: {a.reason}")
    for a in _active(adj, "deduction"):
        lines.append(f"Deduction {CHECK.inr(a.amount)}: {a.reason}")
    if differs:
        lines.append(f"Amount differs from the net payable {CHECK.inr(p.net)}. Reason: {difference_reason}")
    if not ctx.match_passed:
        lines.append("Match not passed (closed by agent decision).")
    if note:
        lines.append(f"Note: {note}")
    lines.append(f"Project {project.project_code}: {CHECK.inr(release)} released from committed, "
                 f"{CHECK.inr(spent_add)} added to spent. The ticket is closed.")
    await T.add_note(session, ft, "work", " ".join(lines), author_id=str(agent_id), author_type="person",
                     on_behalf_of=ft.requester_id)
    await T.set_status(session, ft, "closed", by=str(agent_id), by_type="person", reason="payment recorded",
                       on_behalf_of=ft.requester_id)
    await T.add_note(session, rt, "work", f"Payment recorded on {ft.ticket_number} (UTR {utr}).",
                     author_id=str(agent_id), author_type="person", on_behalf_of=rt.requester_id)
    publish(session, "p2p.payment_recorded", ticket_number=ft.ticket_number, rt_ticket_number=rt.ticket_number,
            payment_id=str(payment.id), po_number=po.po_number, vendor_code=vendor.vendor_code,
            project_code=project.project_code, paid_on=paid_day.isoformat(), amount_paid=str(amount), utr=utr,
            gross=str(p.gross), penalty=str(p.penalty), penalty_waived=str(p.waived),
            penalty_deducted=str(p.penalty_deducted), deductions=str(p.deductions), net=str(p.net),
            amount_differs=differs, difference_reason=F.mask_text(difference_reason) if differs else None,
            match_passed=ctx.match_passed, cancelled_reminders=stopped, by=str(agent_id), trace_id=str(trace.id))
    publish(session, "p2p.budget_spent", ticket_number=ft.ticket_number, project_code=project.project_code,
            payment_id=str(payment.id), committed_released=str(release), spent_added=str(spent_add),
            committed_before=str(before["committed"]), committed_after=str(budget.committed),
            spent_before=str(before["spent"]), spent_after=str(budget.spent), available_after=str(available),
            committed_short=release < po.amount_excl_gst)
    log.info("payment_recorded", extra={"ticket": ft.ticket_number, "amount_differs": differs})
    log.info("budget_spent", extra={"ticket": ft.ticket_number})
    await rate_vendor(session, vendor, reason=f"payment {ft.ticket_number} recorded", ft=ft, payment=payment,
                      settings=settings, now=now)
    await session.flush()
    return {"action": "payment_recorded", "ticket_number": ft.ticket_number, "payment": payment_view(payment)}


async def reverse(session: AsyncSession, agent_id: uuid.UUID, number: str, reason: str, *,
                  settings: Settings | None = None, now: datetime | None = None) -> dict:
    """D4: a mistake is corrected by a reversal (the payment row keeps its amounts) and a new record."""
    reason = _text(reason)
    settings, now = settings or get_settings(), now or _now()
    ctx = await _load(session, agent_id, number)
    ft, rt, po = ctx.ft, ctx.rt, ctx.po
    payment = await session.scalar(select(Payment).where(Payment.ft_ticket_id == ft.id, Payment.status == "recorded")
                                   .with_for_update().execution_options(populate_existing=True))
    if payment is None:
        raise PurchaseError(409, "no_payment", f"{ft.ticket_number} has no recorded payment to reverse.")
    budget = await S.get_budget(session, payment.project_id, lock=True)
    before = {"committed": budget.committed, "spent": budget.spent}
    budget.committed = budget.committed + payment.committed_released
    budget.spent = budget.spent - payment.spent_added
    vendor = await session.get(Vendor, payment.vendor_id)
    project = await session.get(Project, payment.project_id)
    trace = await record_trace(
        session, kind="payment_reversed", trigger="agent_request",
        context={"ticket": ft.ticket_number, "payment_id": str(payment.id), "amount_paid": str(payment.amount_paid),
                 "utr": payment.utr},
        proposal={"action": "reverse_payment"}, resolution={"reversed": True, "reason": F.mask_text(reason)},
        decided_by=str(agent_id), decided_by_type="person", links=_links(ctx, vendor, project))
    payment.status, payment.reversed_by, payment.reversed_at, payment.reversal_reason = (
        "reversed", str(agent_id), now, reason)
    session.add(PaymentAdjustment(ft_ticket_id=ft.id, kind="reversal", amount=None, reason=reason,
                                  payment_id=payment.id, created_by=str(agent_id), created_at=now, trace_id=trace.id))
    await session.flush()
    await T.set_status(session, ft, "in_progress", by=str(agent_id), by_type="person", reason="payment reversed",
                       on_behalf_of=ft.requester_id)
    ft.closed_at = None
    text = (f"Payment of {CHECK.inr(payment.amount_paid)} (UTR {payment.utr}, paid on {MATCH.day(payment.paid_on)}) "
            f"reversed by the finance agent. Reason: {reason} Project {project.project_code}: "
            f"{CHECK.inr(payment.committed_released)} back in committed, {CHECK.inr(payment.spent_added)} taken out "
            "of spent. Record the correct payment on this ticket.")
    await T.add_note(session, ft, "work", text, author_id=str(agent_id), author_type="person",
                     on_behalf_of=ft.requester_id)
    await T.add_note(session, rt, "work", f"Payment on {ft.ticket_number} reversed (UTR {payment.utr}).",
                     author_id=str(agent_id), author_type="person", on_behalf_of=rt.requester_id)
    publish(session, "p2p.payment_reversed", ticket_number=ft.ticket_number, rt_ticket_number=rt.ticket_number,
            payment_id=str(payment.id), amount_paid=str(payment.amount_paid), utr=payment.utr,
            reason=F.mask_text(reason), by=str(agent_id), trace_id=str(trace.id))
    publish(session, "p2p.budget_spent", ticket_number=ft.ticket_number, project_code=project.project_code,
            payment_id=str(payment.id), reversal=True, committed_released=str(-payment.committed_released),
            spent_added=str(-payment.spent_added), committed_before=str(before["committed"]),
            committed_after=str(budget.committed), spent_before=str(before["spent"]), spent_after=str(budget.spent),
            available_after=str(budget.amount - budget.spent - budget.committed))
    log.info("payment_reversed", extra={"ticket": ft.ticket_number})
    log.info("budget_spent", extra={"ticket": ft.ticket_number})
    await rate_vendor(session, vendor, reason=f"payment {ft.ticket_number} reversed", ft=ft, payment=payment,
                      settings=settings, now=now)
    await schedule(session, ft, now=now, settings=settings, ctx=await context(session, ft, rt, po),
                   trigger="reversal")
    await session.flush()
    return {"action": "payment_reversed", "ticket_number": ft.ticket_number, "payment": payment_view(payment)}


# ---------------------------------------------------------------- vendor rating (D2)
async def rate_vendor(session: AsyncSession, vendor: Vendor, *, reason: str, ft: Ticket | None,
                      payment: Payment | None, settings: Settings, now: datetime) -> VendorRating | None:
    """Recompute from the vendor's live payments; a new vendor_ratings row (and vendors.rating) only when the
    value changes. The vendor row is locked so two payments never write the same change twice."""
    vendor = await session.scalar(select(Vendor).where(Vendor.id == vendor.id).with_for_update()
                                  .execution_options(populate_existing=True))
    rows = (await session.execute(select(Payment.rt_ticket_id, Payment.days_late)
                                  .where(Payment.vendor_id == vendor.id, Payment.status == "recorded"))).all()
    rts = [r for r, _ in rows]
    orders, on_time = len(rows), sum(1 for _, d in rows if d == 0)
    first_pass = 0
    for rt_id in rts:
        first = await session.scalar(select(MatchResult.passed).where(MatchResult.ticket_id == rt_id)
                                     .order_by(MatchResult.created_at).limit(1))
        first_pass += 1 if first else 0
    exceptions = (await session.scalar(select(func.count(ExceptionCase.id))
                                       .where(ExceptionCase.rt_ticket_id.in_(rts)))) if rts else 0
    new = CHECK.vendor_rating(orders, on_time, first_pass, exceptions, w_on_time=settings.rating_w_on_time,
                              w_first_pass=settings.rating_w_first_pass, w_exceptions=settings.rating_w_exceptions)
    old = vendor.rating
    if new == old:
        return None
    row = VendorRating(vendor_id=vendor.id, rating=new, previous_rating=old, orders=orders, on_time=on_time,
                       first_pass=first_pass, exceptions=exceptions, reason=reason,
                       ft_ticket_id=ft.id if ft else None, payment_id=payment.id if payment else None, created_at=now)
    session.add(row)
    vendor.rating = new
    await session.flush()
    publish(session, "p2p.vendor_rating_changed", vendor_code=vendor.vendor_code,
            rating=str(new) if new is not None else None, previous_rating=str(old) if old is not None else None,
            orders=orders, on_time=on_time, first_pass=first_pass, exceptions=exceptions, reason=reason,
            ticket_number=ft.ticket_number if ft else None)
    log.info("vendor_rating_changed", extra={"vendor": vendor.vendor_code})
    return row


# ---------------------------------------------------------------- views (finance agents only)
def payment_view(p: Payment) -> dict:
    return {"payment_id": str(p.id), "status": p.status, "paid_on": p.paid_on.isoformat(),
            "amount_paid": str(p.amount_paid), "utr": p.utr, "note": p.note, "gross": str(p.gross),
            "penalty": str(p.penalty_calculated), "penalty_waived": str(p.penalty_waived),
            "deductions": str(p.deductions_total), "net_payable": str(p.net_payable), "match_passed": p.match_passed,
            "amount_differs": p.amount_differs, "difference_reason": p.difference_reason,
            "committed_released": str(p.committed_released), "spent_added": str(p.spent_added),
            "recorded_by": p.recorded_by, "recorded_at": _iso(p.recorded_at), "reversed_by": p.reversed_by,
            "reversed_at": _iso(p.reversed_at), "reversal_reason": p.reversal_reason}


async def _timer_state(session: AsyncSession, ft: Ticket) -> set[str]:
    """Payment timers that went off since the latest reversal (so a reopened FT starts fresh)."""
    since = await session.scalar(select(func.max(Payment.reversed_at)).where(Payment.ft_ticket_id == ft.id))
    query = select(Reminder.kind).where(Reminder.ticket_id == ft.id, Reminder.kind.in_(KINDS),
                                        Reminder.status == "done")
    if since is not None:
        query = query.where(Reminder.created_at >= since)
    return set((await session.scalars(query)).all())


async def state_of(session: AsyncSession, ctx: Ctx) -> str:
    """waiting | ready | due_soon | overdue | paid | cancelled. due_soon / overdue follow the timers, so they move
    with TIME_SCALE exactly like the emails."""
    if ctx.ft.status == "cancelled":
        return "cancelled"
    if await live_payment(session, ctx.ft) is not None:
        return "paid"
    if not ctx.ready:
        return "waiting"
    fired = await _timer_state(session, ctx.ft)
    return "overdue" if "payment_overdue" in fired else "due_soon" if "payment_reminder" in fired else "ready"


async def panel(session: AsyncSession, ft: Ticket, agent_id: uuid.UUID | None) -> dict:
    """The payable part of the FT panel: amounts, adjustments, payments, state and the agent's actions."""
    ctx = await context(session, ft)
    adj = await adjustments(session, ft)
    state = await state_of(session, ctx)
    payments = (await session.scalars(select(Payment).where(Payment.ft_ticket_id == ft.id)
                                      .order_by(Payment.recorded_at))).all()
    live = next((x for x in payments if x.status == "recorded"), None)
    p = payable_for(ctx, adj) if ctx.ready else None
    rt_requester = ctx.rt.requester_id if ctx.rt else None
    mine = agent_id is not None and ft.assigned_agent_id == agent_id and agent_id != rt_requester
    can_adjust = mine and ctx.ready and ft.status not in T.CLOSED and live is None
    payable = None
    if p is not None:
        payable = {"gross": str(p.gross), "taxable": str(p.taxable), "days_late": p.days_late, "rate": str(p.rate),
                   "cap_pct": str(p.cap_pct), "penalty": str(p.penalty), "waived": str(p.waived),
                   "penalty_deducted": str(p.penalty_deducted), "deductions": str(p.deductions), "net": str(p.net),
                   "received_date": _iso(ctx.received), "deliver_by": _iso(ctx.po.deliver_by),
                   "grace_days": ctx.po.grace_days}
    return {"payment_state": state, "payable": payable, "match_passed": ctx.match_passed,
            "due_date": _iso(ctx.invoice.due_date) if ctx.invoice else None,
            "invoice_date": _iso(ctx.invoice.invoice_date) if ctx.invoice else None,
            "adjustments": [{"id": a.id, "kind": a.kind, "amount": str(a.amount) if a.amount is not None else None,
                             "reason": a.reason, "status": a.status, "created_by": a.created_by,
                             "created_at": _iso(a.created_at), "withdrawn_reason": a.withdrawn_reason,
                             "withdrawn_at": _iso(a.withdrawn_at)} for a in adj],
            "payment": payment_view(live) if live else None,
            "earlier_payments": [payment_view(x) for x in payments if x.status == "reversed"],
            "is_assigned_agent": mine,
            "actions": {"waive": can_adjust and p is not None and p.penalty > p.waived,
                        "deduct": can_adjust and p is not None and p.net > 0,
                        "withdraw": can_adjust, "record": can_adjust, "reverse": mine and live is not None}}


async def due_list(session: AsyncSession, items: list[dict]) -> list[dict]:
    """The "Payments due" filter: open FTs that are ready, with due date, net and state, soonest due first."""
    out = []
    for item in items:
        ft = await session.scalar(select(Ticket).where(Ticket.ticket_number == item["ticket_number"]))
        ctx = await context(session, ft)
        if not ctx.ready or ft.status in T.CLOSED:
            continue
        p = payable_for(ctx, await adjustments(session, ft))
        out.append({**item, "due_date": _iso(ctx.invoice.due_date), "net": str(p.net),
                    "payment_state": await state_of(session, ctx), "match_passed": ctx.match_passed,
                    "rt_ticket_number": ctx.rt.ticket_number})
    return sorted(out, key=lambda x: (x["due_date"] or "9999-12-31", x["ticket_number"]))


async def attention(session: AsyncSession, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """payment_overdue: an open FT whose overdue alert went (after its latest reversal) and that is not paid."""
    if not ids:
        return set()
    out = set()
    rows = (await session.scalars(select(Ticket).where(Ticket.id.in_(ids), Ticket.ticket_type == "finance_tracking",
                                                       Ticket.status.not_in(T.CLOSED)))).all()
    for ft in rows:
        if "payment_overdue" in await _timer_state(session, ft) and await live_payment(session, ft) is None:
            out.add(ft.id)
    return out
