"""P4.2 Grafana gauges (app/core/collector.py) and the worker's metrics (app/worker.py).

Counts are checked as differences against a snapshot taken first, because the dev database may hold other tickets.
Everything the tests build is in the rolled-back transaction. The collector's own reads use a READ ONLY transaction
and an advisory lock (no rows), so nothing is left in the dev database."""
import logging
import random
import re
import socket
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from prometheus_client import REGISTRY
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core import collector as C
from app.models import Reminder
from app.settings import get_settings
from app.worker import start_metrics_server
from tests.payment_data import pay, ready_world

D = Decimal


@pytest.fixture
def lock_key(monkeypatch):
    """A lock key of its own, so a P2P service running on the dev database never makes the test a standby."""
    key = random.randint(10**9, 2 * 10**9)
    monkeypatch.setattr(C, "LOCK_KEY", key)
    return key


@pytest_asyncio.fixture
async def engine():
    e = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    yield e
    await e.dispose()


def labelled(snapshot):
    """Every (metric name, label names, label values) the collector would export."""
    out = []
    for family in C.families(snapshot, True, 1.0):
        for sample in family.samples:
            out.append((sample.name, set(sample.labels), list(sample.labels.values())))
    return out


@pytest.mark.asyncio
async def test_counts_follow_tickets_timers_payments_and_budgets(session, identity, tmp_path, monkeypatch):
    settings = get_settings()
    before = await C.snapshot(session, settings)
    w = await ready_world(session, identity, tmp_path, monkeypatch)           # RT closed by the match, FT ready
    mid = await C.snapshot(session, settings)
    ft_key = ("finance_tracking", w.ft.status, "yes")
    assert mid.open_tickets[ft_key] == before.open_tickets[ft_key] + 1
    assert mid.payments_due["ready"] == before.payments_due["ready"] + 1
    # a payment timer 1 hour past due (worker not run) is overdue; one only 1 minute late is not (10 min grace)
    timers = (await session.scalars(select(Reminder).where(Reminder.ticket_id == w.ft.id,
                                                           Reminder.status == "due"))).all()
    assert {t.kind for t in timers} == {"payment_reminder", "payment_overdue"}
    now = datetime.now(timezone.utc)
    by_kind = {t.kind: t for t in timers}
    by_kind["payment_reminder"].due_at = now - timedelta(hours=1)
    by_kind["payment_overdue"].due_at = now - timedelta(minutes=1)
    await session.flush()
    late = await C.snapshot(session, settings, now=now)
    assert late.reminders_overdue["payment_reminder"] == before.reminders_overdue["payment_reminder"] + 1
    assert late.reminders_overdue["payment_overdue"] == before.reminders_overdue["payment_overdue"]
    # the project's budget row is exported with available = amount - committed - spent
    code = w.project.project_code
    if (code, "amount") in mid.budgets:          # shown unless 50 bigger projects exist in the dev database
        assert mid.budgets[(code, "available")] == (mid.budgets[(code, "amount")] - mid.budgets[(code, "committed")]
                                                    - mid.budgets[(code, "spent")])
    assert mid.budget_projects == before.budget_projects + 1
    await pay(session, w)
    after = await C.snapshot(session, settings)
    assert after.amount_paid["today"] == before.amount_paid["today"] + D("177000.00")
    assert after.amount_paid["30d"] == before.amount_paid["30d"] + D("177000.00")
    assert after.payments_due["ready"] == before.payments_due["ready"]
    assert after.open_tickets[ft_key] == before.open_tickets[ft_key]       # the FT closed


@pytest.mark.asyncio
async def test_the_project_cap_sums_the_rest_as_other(session, identity, tmp_path, monkeypatch):
    await ready_world(session, identity, tmp_path, monkeypatch)
    full = await C.snapshot(session, get_settings().model_copy(update={"p2p_metrics_max_projects": 100000}))
    capped = await C.snapshot(session, get_settings().model_copy(update={"p2p_metrics_max_projects": 1}))
    projects = {p for p, _ in capped.budgets}
    assert len(projects - {C.OTHER}) == 1 and (C.OTHER in projects) == (full.budget_projects > 1)
    for kind in C.BUDGET_KINDS:                 # nothing is lost by the cap
        assert sum(v for (p, k), v in capped.budgets.items() if k == kind) == \
            sum(v for (p, k), v in full.budgets.items() if k == kind)


@pytest.mark.asyncio
async def test_labels_are_closed_lists_and_never_personal(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w)
    rows = labelled(await C.snapshot(session, get_settings()))
    assert rows
    for name, label_names, values in rows:
        assert name.startswith("ff_p2p_")
        assert label_names <= C.LABEL_NAMES, (name, label_names)
        for value in values:
            assert "@" not in value and not re.fullmatch(r"(RT|PT|FT|EX)\d{7}", value)
            assert not re.fullmatch(r"[0-9a-f-]{36}", value)                  # no ids
            assert value != w.vendor.vendor_code


@pytest.mark.asyncio
async def test_one_leader_and_the_standby_exports_nothing(engine, lock_key, monkeypatch):
    async def cheap(session, settings, now=None):
        return C.Snapshot(open_tickets={("rt", "new", "yes"): 1})
    monkeypatch.setattr(C, "snapshot", cheap)
    first, second = C.P2PCollector(engine, get_settings()), C.P2PCollector(engine, get_settings())
    try:
        await first.refresh()
        await second.refresh()
        assert first.leader and not second.leader
        assert any(f.name == "ff_p2p_open_tickets" for f in first.collect())
        assert list(second.collect()) == []                                   # a gap, never a double count
        await first.stop()                                                    # the leader goes away ...
        await second.refresh()
        assert second.leader and second.ok                                    # ... and the standby takes over
    finally:
        await first.stop()
        await second.stop()


@pytest.mark.asyncio
async def test_a_failed_read_keeps_the_old_numbers_and_says_so(engine, lock_key, monkeypatch, caplog):
    good = C.Snapshot(quotes_needs_review=3)

    async def works(session, settings, now=None):
        return good

    async def writes(session, settings, now=None):     # the refresh transaction is READ ONLY: a write fails
        await session.execute(text("UPDATE settings SET key = key WHERE false"))
        return C.Snapshot()

    c = C.P2PCollector(engine, get_settings())
    try:
        monkeypatch.setattr(C, "snapshot", works)
        await c.refresh()
        assert c.ok and c.snapshot is good
        monkeypatch.setattr(C, "snapshot", writes)
        with caplog.at_level(logging.WARNING, logger="p2p.metrics"):
            await c.refresh()                                                 # never raises
        assert not c.ok and c.snapshot is good
        assert any(r.msg == "p2p_metrics_refresh_failed" for r in caplog.records)
        ok = next(f for f in c.collect() if f.name == "ff_p2p_collector_ok")
        assert ok.samples[0].value == 0
    finally:
        await c.stop()


@pytest.mark.asyncio
async def test_start_logs_the_mode_and_pid(engine, lock_key, monkeypatch, caplog):
    async def cheap(session, settings, now=None):
        return C.Snapshot()
    monkeypatch.setattr(C, "snapshot", cheap)
    c = C.P2PCollector(engine, get_settings())
    try:
        with caplog.at_level(logging.INFO, logger="p2p.metrics"):
            await c.start()
        [started] = [r for r in caplog.records if r.msg == "p2p_metrics_collector_started"]
        assert started.mode == "leader" and started.pid > 0
    finally:
        await c.stop()


# ---------------------------------------------------------------- the P2P worker's metrics
def test_the_tick_log_line_sets_the_worker_heartbeat():
    from app.core.telemetry import LogMetricsHandler
    record = logging.getLogger("p2p.worker").makeRecord("p2p.worker", logging.INFO, __file__, 1, "no timers", None,
                                                        None, extra={"due": 0, "ms": 12.5})
    LogMetricsHandler().emit(record)                  # the handler install_logging_extras() puts on the root logger
    value = REGISTRY.get_sample_value("ff_p2p_worker_last_tick_timestamp_seconds")
    assert value is not None and abs(value - datetime.now(timezone.utc).timestamp()) < 60


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_the_worker_serves_metrics_on_its_port_and_port_0_is_off():
    assert start_metrics_server(get_settings().model_copy(update={"p2p_worker_metrics_port": 0})) is None
    port = free_port()
    server = start_metrics_server(get_settings().model_copy(update={"p2p_worker_metrics_port": port,
                                                                    "p2p_worker_metrics_host": "127.0.0.1"}))
    try:
        body = urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5).read().decode()
        assert "ff_p2p_worker_last_tick_timestamp_seconds" in body
    finally:
        server.shutdown()
        server.server_close()
