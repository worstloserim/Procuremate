"""P4.1: payment timers (docs/P2P_DESIGN.md section 7; owner decisions 29 Nov): a reminder 3 days before the due
date and ONE overdue alert at the start of the day after the due date (IST), P2P time / TIME_SCALE; paying cancels
them; the worker's catch-up gives ready FTs without timers their timers. Every test rolls back."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Invoice, Reminder
from app.settings import get_settings
from app.supervisor import approval as A
from app.supervisor import payments as PAY
from tests.payment_data import pay, ready_world
from tests.purchase_data import events
from tests.test_approval import only_these_reminders
from tests.test_rfq import mails, notes

SECOND = timedelta(seconds=1)


async def timers(session, ft, status: str = "due") -> dict[str, Reminder]:
    rows = (await session.scalars(select(Reminder).where(Reminder.ticket_id == ft.id, Reminder.kind.in_(PAY.KINDS),
                                                         Reminder.status == status)
                                  .execution_options(populate_existing=True))).all()
    return {r.kind: r for r in rows}


async def due_date(session, w):
    return (await session.scalar(select(Invoice).where(Invoice.po_id == w.po.id, Invoice.status == "complete"))
            ).due_date


@pytest.mark.asyncio
async def test_schedule_uses_ist_days_and_time_scale(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    assert set(await timers(session, w.ft)) == {"payment_reminder", "payment_overdue"}   # set when the match passed
    for r in (await timers(session, w.ft)).values():                  # start again with fixed settings and time
        r.status = "cancelled"
    await session.flush()
    due = await due_date(session, w)
    now = datetime.now(timezone.utc)
    real = get_settings().model_copy(update={"time_scale": 1.0})
    assert await PAY.schedule(session, w.ft, now=now, settings=real) is True
    t = await timers(session, w.ft)
    assert t["payment_reminder"].due_at == PAY._ist_start(due - timedelta(days=3))
    assert t["payment_overdue"].due_at == PAY._ist_start(due + timedelta(days=1))     # the day AFTER the due date
    assert await PAY.schedule(session, w.ft, now=now, settings=real) is False        # once
    for r in t.values():
        r.status = "cancelled"
    await session.flush()
    demo = get_settings().model_copy(update={"time_scale": 1440.0})
    await PAY.schedule(session, w.ft, now=now, settings=demo)
    t = await timers(session, w.ft)
    assert t["payment_overdue"].due_at == now + (PAY._ist_start(due + timedelta(days=1)) - now) / 1440


@pytest.mark.asyncio
async def test_reminder_then_one_overdue_alert_then_paying_stops_everything(session, identity, tmp_path,
                                                                           monkeypatch):
    await only_these_reminders(session)
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    t = await timers(session, w.ft)
    await A.run_due(session, now=t["payment_reminder"].due_at + SECOND, identity=identity)
    [mail] = await mails(session, w.ft, "payment_reminder")
    assert mail.to_user_ids == [w.agent] and "payment due on" in mail.subject and "Net payable ₹1,77,000" in mail.body
    assert "is due on" in (await notes(session, w.ft, "work"))[-1].body
    assert (await PAY.panel(session, w.ft, w.agent))["payment_state"] == "due_soon"
    assert await PAY.attention(session, [w.ft.id]) == set()
    await A.run_due(session, now=t["payment_overdue"].due_at + SECOND, identity=identity)
    [alert] = await mails(session, w.ft, "payment_overdue")
    assert "payment overdue" in alert.subject
    assert (await PAY.panel(session, w.ft, w.agent))["payment_state"] == "overdue"
    assert await PAY.attention(session, [w.ft.id]) == {w.ft.id}
    assert len(await events(session, "p2p.payment_overdue_sent", ticket_number=w.ft.ticket_number)) == 1
    await A.run_due(session, now=t["payment_overdue"].due_at + timedelta(days=5), identity=identity)
    assert len(await mails(session, w.ft, "payment_overdue")) == 1                   # one alert, not daily
    await pay(session, w)
    assert await PAY.attention(session, [w.ft.id]) == set()


@pytest.mark.asyncio
async def test_paying_before_the_reminder_cancels_both_timers(session, identity, tmp_path, monkeypatch):
    await only_these_reminders(session)
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    t = await timers(session, w.ft)
    await pay(session, w)
    assert await timers(session, w.ft) == {}
    assert set(await timers(session, w.ft, "cancelled")) == {"payment_reminder", "payment_overdue"}
    await A.run_due(session, now=t["payment_overdue"].due_at + SECOND, identity=identity)
    assert await mails(session, w.ft, "payment_reminder") == [] and await mails(session, w.ft, "payment_overdue") == []


@pytest.mark.asyncio
async def test_the_catch_up_sets_timers_for_ready_fts_once(session, identity, tmp_path, monkeypatch):
    """FTs that were ready before P4.1 (no payment timers) get them from the worker; idempotent; an FT that is not
    ready writes nothing."""
    real = PAY.schedule

    async def before_p41(*args, **kwargs):
        return False
    monkeypatch.setattr(PAY, "schedule", before_p41)
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    monkeypatch.setattr(PAY, "schedule", real)
    assert await timers(session, w.ft) == {}
    from tests.invoice_data import invoice_world, ticket_of
    from tests.match_data import child
    waiting = await invoice_world(session, identity, tmp_path, monkeypatch)          # approved, no invoice
    waiting_ft = await child(session, await ticket_of(session, waiting), "finance_tracking")
    before = len(await notes(session, waiting_ft, "work"))
    ids = [w.ft.id, waiting_ft.id]
    assert await PAY.catch_up(session, only=ids) == 1
    assert set(await timers(session, w.ft)) == {"payment_reminder", "payment_overdue"}
    assert (await events(session, "p2p.penalty_calculated", ticket_number=w.ft.ticket_number))[0]["trigger"] == \
        "catch_up"
    assert await PAY.catch_up(session, only=ids) == 0                                  # once
    assert len(await notes(session, waiting_ft, "work")) == before and await timers(session, waiting_ft) == {}
    assert await mails(session, w.ft, "payment_reminder") == []                         # no email at scheduling
