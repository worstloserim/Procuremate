"""P4.1: record the payment, waive, deduct, withdraw, reverse; budget, vendor rating, events and traces
(docs/P2P_DESIGN.md section 4 stages 11-12, sections 6, 10, 12, 13; owner decisions 29 Nov). Supervisor called
directly with the test session. Every test rolls back; nothing is left in the dev database."""
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError

from app.models import DecisionTrace, Payment, PurchaseOrder, Reminder, Vendor, VendorRating
from app.supervisor import payments as PAY
from app.tools.errors import PurchaseError
from tests.invoice_data import today
from tests.payment_data import (adjustments_of, available, budget_of, fresh, pay, payments_of, ready_world)
from tests.purchase_data import events, make_agent
from tests.test_rfq import notes

D = Decimal


async def refused(coro) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await coro
    return error.value


# ---------------------------------------------------------------- record and close
@pytest.mark.asyncio
async def test_record_closes_the_ft_moves_the_budget_and_rates_the_vendor(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    panel = await PAY.panel(session, w.ft, w.agent)
    assert panel["payment_state"] == "ready" and panel["match_passed"] is True
    assert panel["payable"]["gross"] == "177000.00" and panel["payable"]["penalty"] == "0.00"
    assert panel["payable"]["net"] == "177000.00" and panel["actions"]["record"] is True
    assert panel["actions"]["waive"] is False                                   # no penalty to waive
    b = await budget_of(session, w)
    before = (b.amount, b.spent, b.committed, available(b))
    assert before[2] == D("150000.00")                                          # the PO is committed (P2.4)

    done = await pay(session, w, note="paid in the bank")
    assert done["action"] == "payment_recorded" and done["payment"]["amount_paid"] == "177000.00"
    ft = await fresh(session, w.ft)
    assert ft.status == "closed"
    b = await budget_of(session, w)
    # committed released in full; spent += taxable - penalty deducted; available = amount - spent - committed
    assert (b.spent, b.committed) == (before[1] + D("150000.00"), before[2] - D("150000.00"))
    assert available(b) == before[3] == b.amount - b.spent - b.committed
    [p] = await payments_of(session, w.ft)
    assert (p.status, p.committed_released, p.spent_added, p.amount_differs) == ("recorded", D("150000.00"),
                                                                              D("150000.00"), False)
    work = (await notes(session, w.ft, "work"))[-1].body
    assert "UTR UTR12345678" in work and "Net payable ₹1,77,000" in work and "The ticket is closed" in work
    assert (await notes(session, w.rt, "work"))[-1].body == f"Payment recorded on {w.ft.ticket_number} (UTR UTR12345678)."
    assert [n.body for n in await notes(session, w.rt, "customer")][-1].startswith("Your order is delivered")   # none new
    assert await session.scalar(select(Reminder.id).where(Reminder.ticket_id == w.ft.id, Reminder.status == "due")) \
        is None                                                                 # paying cancels the timers
    [e] = await events(session, "p2p.payment_recorded", ticket_number=w.ft.ticket_number)
    assert e["utr"] == "UTR12345678" and e["net"] == "177000.00" and e["by"] == str(w.agent) and "@" not in str(e)
    trace = await session.get(DecisionTrace, p.trace_id)
    assert trace.kind == "payment_recorded" and trace.decided_by == str(w.agent)
    [s] = await events(session, "p2p.budget_spent", ticket_number=w.ft.ticket_number)
    assert s["committed_released"] == "150000.00" and s["spent_added"] == "150000.00"
    # vendor rating: one paid order, on time, first match passed, no exception -> 5.0
    vendor = await session.scalar(select(Vendor).where(Vendor.id == w.vendor.id).execution_options(
        populate_existing=True))
    assert vendor.rating == D("5.0")
    [r] = (await session.scalars(select(VendorRating).where(VendorRating.vendor_id == vendor.id))).all()
    assert (r.rating, r.previous_rating, r.orders, r.on_time, r.first_pass, r.exceptions) == (D("5.0"), None, 1, 1,
                                                                                            1, 0)
    assert (await events(session, "p2p.vendor_rating_changed", vendor_code=vendor.vendor_code))[0]["rating"] == "5.0"
    assert (await PAY.panel(session, ft, w.agent))["payment_state"] == "paid"


@pytest.mark.asyncio
async def test_one_payment_per_ft_and_the_same_request_returns_it(session, identity, tmp_path, monkeypatch):
    """The sequential outcome test: two Record payment calls give exactly one payment and one 409."""
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    first = await pay(session, w, request_id="req-pay-1")
    again = await pay(session, w, request_id="req-pay-1")
    assert again["action"] == "unchanged" and again["payment"]["payment_id"] == first["payment"]["payment_id"]
    error = await refused(pay(session, w, request_id="req-pay-2"))
    assert (error.status, error.code) == (409, "already_paid")
    assert len(await payments_of(session, w.ft)) == 1


@pytest.mark.asyncio
async def test_the_unique_index_allows_one_live_payment(session, identity, tmp_path, monkeypatch):
    """The last word on a race: a second 'recorded' payment for the same FT cannot be stored."""
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w)
    [p] = await payments_of(session, w.ft)
    copy = {c.name: getattr(p, c.name) for c in Payment.__table__.columns if c.name not in ("id", "request_id")}
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            session.add(Payment(**copy, request_id="another-request"))
            await session.flush()


@pytest.mark.asyncio
async def test_record_locks_po_rt_ft_then_budget(session, identity, tmp_path, monkeypatch):
    """The rolled-back lock test: the FT row and the budget row are taken FOR UPDATE before the payment is written,
    so a second Record payment waits for the first and then sees the FT closed (409)."""
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    statements = []
    sync_engine = (await session.connection()).sync_engine

    def watch(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", watch)
    try:
        await pay(session, w)
    finally:
        event.remove(sync_engine, "before_cursor_execute", watch)
    locks = [i for i, s in enumerate(statements) if "FOR UPDATE" in s]
    order = [("purchase_orders" if "FROM purchase_orders" in statements[i] else
              "budgets" if "FROM budgets" in statements[i] else
              "vendors" if "FROM vendors" in statements[i] else "tickets") for i in locks]
    assert order[:4] == ["purchase_orders", "tickets", "tickets", "budgets"]      # PO -> RT -> FT -> budget
    insert = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO payments"))
    assert locks[3] < insert
    xmax = await session.scalar(text("SELECT xmax::text FROM tickets WHERE id = :id"), {"id": w.ft.id})
    assert xmax != "0"                                                          # the FT row is locked


# ---------------------------------------------------------------- refusals
@pytest.mark.asyncio
async def test_record_refusals(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    number = w.ft.ticket_number
    assert (await refused(pay(session, w, paid_on=today() + timedelta(days=1)))).code == "invalid_date"
    assert (await refused(pay(session, w, paid_on=today() - timedelta(days=1)))).code == "invalid_date"  # < invoice
    assert (await refused(pay(session, w, utr="UTR-1"))).code == "invalid_utr"
    assert (await refused(pay(session, w, amount="177000.01"))).code == "invalid_amount"     # > grand total
    assert (await refused(pay(session, w, amount="170000"))).code == "difference_reason_required"
    other = await make_agent(session, identity)
    error = await refused(PAY.record(session, other, number, paid_on=today().isoformat(), amount_paid="177000",
                                     utr="UTR12345678"))
    assert (error.status, error.code) == (403, "not_assigned_agent")
    w.ft.assigned_agent_id = w.rt.requester_id                                 # separation of duties
    await session.flush()
    error = await refused(PAY.record(session, w.rt.requester_id, number, paid_on=today().isoformat(),
                                     amount_paid="177000", utr="UTR12345678"))
    assert (error.status, error.code) == (422, "is_requester")
    assert await payments_of(session, w.ft) == []


@pytest.mark.asyncio
async def test_a_different_amount_needs_a_reason_and_is_flagged(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w, amount="176000", difference_reason="Rs 1,000 held for a missing cable")
    [p] = await payments_of(session, w.ft)
    assert p.amount_differs and p.difference_reason.startswith("Rs 1,000")
    [e] = await events(session, "p2p.payment_recorded", ticket_number=w.ft.ticket_number)
    assert e["amount_differs"] is True and e["amount_paid"] == "176000.00" and e["net"] == "177000.00"


@pytest.mark.asyncio
async def test_not_ready_ft_cannot_be_paid(session, identity, tmp_path, monkeypatch):
    from tests.invoice_data import invoice_world, ticket_of
    from tests.match_data import child
    w = await invoice_world(session, identity, tmp_path, monkeypatch)              # approved, no invoice yet
    ft = await child(session, await ticket_of(session, w), "finance_tracking")
    assert ft is not None                                                        # P4.1: opened at the approval
    assert (await PAY.panel(session, ft, w.agent))["payment_state"] == "waiting"
    error = await refused(PAY.record(session, w.agent, ft.ticket_number, paid_on=today().isoformat(),
                                     amount_paid="1", utr="UTR12345678"))
    assert (error.status, error.code) == (409, "not_ready")


# ---------------------------------------------------------------- penalty, waiver, deductions
@pytest.mark.asyncio
async def test_late_delivery_penalty_waiver_and_deduction(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch, late_days=4)
    p = (await PAY.panel(session, w.ft, w.agent))["payable"]
    assert (p["days_late"], p["penalty"], p["net"]) == (4, "3000.00", "174000.00")   # 2% of Rs 1,50,000
    [calc] = await events(session, "p2p.penalty_calculated", ticket_number=w.ft.ticket_number)
    assert calc["days_late"] == 4 and calc["penalty"] == "3000.00" and calc["base"] == "invoice_taxable"
    assert (await refused(PAY.waive(session, w.agent, w.ft.ticket_number, "3000.01", "too much"))).code == \
        "invalid_amount"
    done = await PAY.waive(session, w.agent, w.ft.ticket_number, "1000", "vendor told us in advance")
    assert done["net"] == "175000.00"
    trace = (await events(session, "p2p.penalty_waived", ticket_number=w.ft.ticket_number))[0]["trace_id"]
    assert (await session.get(DecisionTrace, __import__("uuid").UUID(trace))).kind == "penalty_waived"
    done = await PAY.add_deduction(session, w.agent, w.ft.ticket_number, "1500", "TDS 1%")
    assert done["net"] == "173500.00"
    assert (await refused(PAY.add_deduction(session, w.agent, w.ft.ticket_number, "173500.01", "too much"))).code \
        == "invalid_amount"                                                      # net never below 0
    b = await budget_of(session, w)
    spent, committed = b.spent, b.committed
    await pay(session, w)
    [pmt] = await payments_of(session, w.ft)
    assert (pmt.penalty_calculated, pmt.penalty_waived, pmt.penalty_deducted, pmt.deductions_total,
            pmt.net_payable) == (D("3000.00"), D("1000.00"), D("2000.00"), D("1500.00"), D("173500.00"))
    b = await budget_of(session, w)
    # spent = taxable - penalty deducted; the TDS deduction does not change spent (owner change 3)
    assert (b.spent - spent, committed - b.committed) == (D("148000.00"), D("150000.00"))
    work = (await notes(session, w.ft, "work"))[-1].body
    assert "Waiver ₹1,000: vendor told us in advance" in work and "Deduction ₹1,500: TDS 1%" in work
    # on time = no penalty days, so this vendor's first order counts as late: 1 + 4 x (0 + 0.3 + 0.2) = 3.0
    assert (await session.get(Vendor, w.vendor.id)).rating == D("3.0")


@pytest.mark.asyncio
async def test_withdraw_a_deduction_before_the_payment(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    done = await PAY.add_deduction(session, w.agent, w.ft.ticket_number, "500", "typed by mistake")
    out = await PAY.withdraw(session, w.agent, w.ft.ticket_number, done["adjustment_id"], "wrong ticket")
    assert out["net"] == "177000.00"
    [row] = await adjustments_of(session, w.ft)
    assert (row.status, row.withdrawn_reason) == ("withdrawn", "wrong ticket")            # kept, never deleted
    assert (await refused(PAY.withdraw(session, w.agent, w.ft.ticket_number, row.id, "again"))).code == \
        "already_withdrawn"
    await pay(session, w)
    assert (await refused(PAY.add_deduction(session, w.agent, w.ft.ticket_number, "1", "late"))).code == \
        "already_paid"


@pytest.mark.asyncio
async def test_match_not_passed_needs_a_deduction_or_a_note(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch, passed=False)
    panel = await PAY.panel(session, w.ft, w.agent)
    assert panel["match_passed"] is False and panel["payment_state"] == "ready"
    assert panel["payable"]["gross"] == "165200.00"
    assert (await refused(pay(session, w))).code == "note_required"
    await pay(session, w, note="credit note CN-7 covers the price difference")
    [p] = await payments_of(session, w.ft)
    assert p.match_passed is False
    b = await budget_of(session, w)
    assert b.spent >= D("140000.00")          # the invoice taxable (Rs 1,40,000), not the PO value
    assert p.spent_added == D("140000.00") and p.committed_released == D("150000.00")


# ---------------------------------------------------------------- reversal
@pytest.mark.asyncio
async def test_reversal_undoes_the_budget_reopens_the_ft_and_allows_a_new_record(session, identity, tmp_path,
                                                                                monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    b = await budget_of(session, w)
    before = (b.spent, b.committed)
    await pay(session, w, utr="WRONG123456")
    assert (await refused(PAY.reverse(session, w.agent, w.ft.ticket_number, " "))).code == "reason_required"
    done = await PAY.reverse(session, w.agent, w.ft.ticket_number, "wrong UTR typed")
    assert done["payment"]["status"] == "reversed"
    b = await budget_of(session, w)
    assert (b.spent, b.committed) == before                                     # exactly undone
    ft = await fresh(session, w.ft)
    assert ft.status == "in_progress" and ft.closed_at is None
    assert await session.scalar(select(Reminder.id).where(Reminder.ticket_id == ft.id, Reminder.status == "due",
                                                          Reminder.kind == "payment_overdue")) is not None
    vendor = await session.get(Vendor, w.vendor.id)
    assert vendor.rating is None                                                # no live payment left
    assert [r.rating for r in (await session.scalars(select(VendorRating).where(
        VendorRating.vendor_id == vendor.id).order_by(VendorRating.id))).all()] == [D("5.0"), None]
    kinds = [a.kind for a in await adjustments_of(session, ft)]
    assert kinds == ["reversal"]
    assert (await events(session, "p2p.payment_reversed", ticket_number=ft.ticket_number))[0]["utr"] == "WRONG123456"
    await pay(session, w, utr="RIGHT123456")
    assert [(p.status, p.utr) for p in await payments_of(session, ft)] == [("reversed", "WRONG123456"),
                                                                           ("recorded", "RIGHT123456")]
    assert (await budget_of(session, w)).committed == before[1] - D("150000.00")
    assert (await refused(PAY.reverse(session, await make_agent(session, identity), ft.ticket_number, "x"))).status \
        == 403


# ---------------------------------------------------------------- budget: two FTs on one project
@pytest.mark.asyncio
async def test_two_fts_on_the_same_project_paid_one_after_the_other(session, identity, tmp_path, monkeypatch):
    """Two purchases charged to one project (the second PO is moved onto the first project's budget, as if it had
    been raised there). available = amount - spent - committed before and after each payment."""
    a = await ready_world(session, identity, tmp_path, monkeypatch)
    b_world = await ready_world(session, identity, tmp_path, monkeypatch, passed=False)
    first, second = await budget_of(session, a), await budget_of(session, b_world)
    second.committed -= b_world.po.amount_excl_gst
    first.committed += b_world.po.amount_excl_gst
    b_world.po.project_id = a.po.project_id
    await session.flush()
    budget = await budget_of(session, a)
    start = (budget.spent, budget.committed, available(budget))
    await pay(session, a)
    budget = await budget_of(session, a)
    assert (budget.spent, budget.committed) == (start[0] + D("150000.00"), start[1] - D("150000.00"))
    assert available(budget) == start[2]                                         # matched at the PO value
    await pay(session, b_world, note="credit note agreed")
    budget = await budget_of(session, a)
    # the second invoice was Rs 1,40,000 on a Rs 1,50,000 PO: Rs 10,000 comes back to available
    assert (budget.spent, budget.committed) == (start[0] + D("290000.00"), start[1] - D("300000.00"))
    assert available(budget) == start[2] + D("10000.00") == budget.amount - budget.spent - budget.committed


@pytest.mark.asyncio
async def test_closed_undelivered_quantity_frees_its_budget_at_payment(session, identity, tmp_path, monkeypatch):
    """The P3.2 short case: 1 of 2 received, the rest closed, a corrected invoice for 1 passes. Paying releases the
    whole PO (Rs 1,50,000) from committed and adds only Rs 75,000 to spent."""
    from app.models import Ticket
    from app.supervisor import exceptions as EXC
    from tests.invoice_data import invoice_world, ticket_of
    from tests.match_data import cases, child, confirm, invoice
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    await confirm(session, identity, w, "short_quantity", quantity_received="1")
    [ex] = await cases(session, w)
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    await EXC.close_undelivered(session, w.agent, ex_ticket.ticket_number, "vendor out of stock", identity)
    await invoice(session, identity, w, number="INV-0043", qty=1)
    w.rt = await ticket_of(session, w)
    w.ft = await child(session, w.rt, "finance_tracking")
    assert w.rt.status == "closed"
    b = await budget_of(session, w)
    start = (b.spent, b.committed, available(b))
    await pay(session, w)
    b = await budget_of(session, w)
    assert (b.spent - start[0], start[1] - b.committed) == (D("75000.00"), D("150000.00"))
    assert available(b) == start[2] + D("75000.00")


# ---------------------------------------------------------------- FT opens at approval
@pytest.mark.asyncio
async def test_exactly_one_ft_per_rt(session, identity, tmp_path, monkeypatch):
    from app.models import Ticket
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    count = (await session.scalars(select(Ticket).where(Ticket.requisition_id == w.rt.requisition_id,
                                                        Ticket.ticket_type == "finance_tracking"))).all()
    assert len(count) == 1
    first = [n.body for n in await notes(session, w.ft, "work")][0]
    assert "opened when the partner approved the request" in first


@pytest.mark.asyncio
async def test_an_rt_approved_before_p41_gets_its_ft_at_the_match(session, identity, tmp_path, monkeypatch):
    from app.models import Ticket
    from app.supervisor import match as MATCH
    real = MATCH.ensure_ft

    async def old_approval(session_, rt, *, opened_by="match"):
        return None if opened_by == "approval" else await real(session_, rt, opened_by=opened_by)
    monkeypatch.setattr(MATCH, "ensure_ft", old_approval)
    from tests.invoice_data import invoice_world, ticket_of
    from tests.match_data import child, confirm, invoice
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    rt = await ticket_of(session, w)
    assert await child(session, rt, "finance_tracking") is None                  # like the tickets before P4.1
    await invoice(session, identity, w)
    await confirm(session, identity, w)
    ft = await child(session, rt, "finance_tracking")
    assert ft is not None and "opened when the three-way match first ran" in (await notes(session, ft, "work"))[0].body
    assert len((await session.scalars(select(Ticket).where(Ticket.requisition_id == rt.requisition_id,
                                                           Ticket.ticket_type == "finance_tracking"))).all()) == 1


@pytest.mark.asyncio
async def test_an_rt_closed_without_a_po_cancels_its_ft(session, identity, tmp_path, monkeypatch):
    """Owner decision 29 Nov: all vendors declined -> the RT closes before any PO -> the FT is cancelled."""
    from tests.match_data import child
    from tests.test_finalise import answer, build
    w = await build(session, identity, tmp_path, monkeypatch)
    ft = await child(session, w.ticket, "finance_tracking")
    assert ft.status == "in_progress"                                            # opened at the approval
    for v in w.vendors:
        await answer(session, identity, w, v)
    ft = await fresh(session, ft)
    assert ft.status == "cancelled"
    assert "nothing to pay" in (await notes(session, ft, "work"))[-1].body
    assert (await PAY.panel(session, ft, w.agent))["payment_state"] == "cancelled"
