"""Test helpers for P4.1 (payment and close). The world is invoice_world (P3.1): one PO for 2 units at Rs 75,000,
GST 18% (Rs 1,50,000 excl. GST, Rs 1,77,000 incl. GST), company default penalty 0.5% per day, maximum 10%, 2 grace
days; payment terms 30 days after invoice. Everything is in the test's rolled-back transaction."""
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.models import Budget, Payment, PaymentAdjustment, Ticket
from app.supervisor import exceptions as EXC
from app.supervisor import payments as PAY
from tests.invoice_data import invoice_world, ticket_of, today
from tests.match_data import cases, child, confirm, invoice


async def ready_world(session, identity, tmp_path, monkeypatch, *, late_days: int = 0, passed: bool = True):
    """An FT ready for payment. late_days > 0 moves the PO's Deliver by back so the delivery (received today) is
    that many days late after the grace days. passed=False: the match fails (unit price) and the agent closes it
    as resolved (match not passed)."""
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    if late_days:
        w.po.deliver_by = today() - timedelta(days=w.po.grace_days + late_days)
        await session.flush()
    if passed:
        await invoice(session, identity, w)
        await confirm(session, identity, w)
    else:
        await invoice(session, identity, w, unit=70000)        # Rs 1,40,000 excl. GST, Rs 1,65,200 incl. GST
        await confirm(session, identity, w)
        [ex] = await cases(session, w)
        ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
        await EXC.resolve(session, w.agent, ex_ticket.ticket_number, "credit note CN-7 agreed")
    w.rt = await ticket_of(session, w)
    w.ft = await child(session, w.rt, "finance_tracking")
    return w


async def pay(session, w, *, amount=None, utr: str = "UTR12345678", paid_on=None, request_id: str | None = None,
              **extra) -> dict:
    if amount is None:
        amount = (await PAY.panel(session, w.ft, w.agent))["payable"]["net"]
    return await PAY.record(session, w.agent, w.ft.ticket_number, paid_on=(paid_on or today()).isoformat(),
                            amount_paid=amount, utr=utr, request_id=request_id or f"test-{uuid.uuid4()}", **extra)


async def budget_of(session, w) -> Budget:
    return await session.scalar(select(Budget).where(Budget.project_id == w.po.project_id)
                                .execution_options(populate_existing=True))


def available(b: Budget) -> Decimal:
    return b.amount - b.spent - b.committed


async def payments_of(session, ft) -> list[Payment]:
    return list((await session.scalars(select(Payment).where(Payment.ft_ticket_id == ft.id)
                                       .order_by(Payment.recorded_at)
                                       .execution_options(populate_existing=True))).all())


async def adjustments_of(session, ft) -> list[PaymentAdjustment]:
    return list((await session.scalars(select(PaymentAdjustment).where(PaymentAdjustment.ft_ticket_id == ft.id)
                                       .order_by(PaymentAdjustment.id)
                                       .execution_options(populate_existing=True))).all())


async def fresh(session, ticket: Ticket) -> Ticket:
    return await session.scalar(select(Ticket).where(Ticket.id == ticket.id).execution_options(populate_existing=True))
