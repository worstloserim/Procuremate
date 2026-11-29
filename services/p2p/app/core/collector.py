"""P2P gauges for Grafana (Batch P4.2; docs/P2P_DESIGN.md section 11 Monitoring).

Counters come from log events (telemetry.py). Numbers that only the database knows (open tickets, overdue reminders,
holds, open exceptions, payments due, budgets) come from this small READ-ONLY collector:

  refresh()     every P2P_METRICS_REFRESH_SECONDS (60) a background task in the P2P API reads the numbers in one
                READ ONLY transaction and keeps them as one in-memory snapshot.
  collect()     /metrics yields from that snapshot, so a scrape never touches the database.

Exactly one collector (owner requirement, 29 Nov): only the process that holds a PostgreSQL session advisory lock
(fixed key) refreshes and exports the gauges. Any other process (a second uvicorn worker or container) is on standby:
it exports nothing and tries for the lock again every interval. So a gauge is never counted twice. The P2P worker
never starts a collector.

Labels are closed lists only (types, statuses, kinds, reasons, windows) plus project codes, capped at
P2P_METRICS_MAX_PROJECTS (the rest is summed as project="other"). No ticket numbers, names, emails, UTRs, vendor or
agent ids. Amounts are values, never labels. A failure keeps the old snapshot and sets ff_p2p_collector_ok 0; it
never breaks a request (rule 13).
"""
import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from prometheus_client import REGISTRY
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.settings import Settings

log = logging.getLogger("p2p.metrics")

LOCK_KEY = 7_005_042          # any fixed number; only the P2P collector uses it
IST = timezone(timedelta(hours=5, minutes=30))

TICKET_TYPES = ("rt", "procurement", "finance_tracking", "exception")
OPEN_STATUSES = ("new", "awaiting_procurement", "awaiting_requester_confirmation", "awaiting_partner_approval",
                 "awaiting_vendor_details", "in_progress", "pending")
REMINDER_KINDS = ("approval_reminder", "approval_expiry", "sourcing_check", "confirm_reminder", "confirm_expiry",
                  "rfq_vendor_reminder", "rfq_agent_check", "quote_read", "rfq_finalise_due", "quote_validity",
                  "po_vendor_reminder", "po_agent_alert", "po_reply_read", "fresh_rfq", "invoice_read",
                  "delivery_reminder", "delivery_agent_alert", "match_due", "payment_reminder", "payment_overdue")
HOLD_REASONS = ("quote_expired", "vendor_inactive", "no_quote_email", "company_details_missing",
                "penalty_terms_missing")
EXCEPTION_KINDS = ("mismatch", "short", "return")
PAYMENT_STATES = ("ready", "due_soon", "overdue")
PAID_WINDOWS = {"today": 0, "7d": 6, "30d": 29}      # days before today (IST) that count
BUDGET_KINDS = ("amount", "committed", "spent", "available")
OTHER = "other"

# Every label name this collector may use (a test checks it: nothing personal ever becomes a label)
LABEL_NAMES = {"type", "status", "assigned", "kind", "reason", "state", "window", "project"}


@dataclass
class Snapshot:
    open_tickets: dict[tuple[str, str, str], int] = field(default_factory=dict)   # (type, status, assigned)
    reminders_overdue: dict[str, int] = field(default_factory=dict)
    quotes_needs_review: int = 0
    invoices_needs_review: int = 0
    po_on_hold: dict[str, int] = field(default_factory=dict)
    open_exceptions: dict[str, int] = field(default_factory=dict)
    payments_due: dict[str, int] = field(default_factory=dict)
    amount_paid: dict[str, Decimal] = field(default_factory=dict)
    budgets: dict[tuple[str, str], Decimal] = field(default_factory=dict)          # (project, kind)
    budget_projects: int = 0


# ---------------------------------------------------------------- the numbers (read only)
async def snapshot(session: AsyncSession, settings: Settings, now: datetime | None = None) -> Snapshot:
    """Read every gauge value. Only SELECTs; the caller decides the transaction (READ ONLY in production)."""
    now = now or datetime.now(timezone.utc)
    s = Snapshot()
    s.open_tickets = {key: 0 for key in ((t, st, a) for t in TICKET_TYPES for st in OPEN_STATUSES
                                         for a in ("yes", "no"))}
    rows = await session.execute(text(
        "SELECT ticket_type, status, assigned_agent_id IS NOT NULL AS assigned, count(*) FROM tickets "
        "WHERE status NOT IN ('closed', 'cancelled') GROUP BY 1, 2, 3"))
    for ticket_type, status, assigned, n in rows:
        key = (ticket_type, status, "yes" if assigned else "no")
        if key in s.open_tickets:          # an unknown value is never a new label
            s.open_tickets[key] += n

    s.reminders_overdue = dict.fromkeys(REMINDER_KINDS, 0)
    late = now - timedelta(seconds=settings.p2p_metrics_overdue_grace_seconds)
    rows = await session.execute(text(
        "SELECT kind, count(*) FROM reminders WHERE status = 'due' AND due_at < :late GROUP BY kind"), {"late": late})
    for kind, n in rows:
        if kind in s.reminders_overdue:
            s.reminders_overdue[kind] = n

    s.quotes_needs_review = await session.scalar(text(
        "SELECT count(*) FROM quotes q JOIN rfq_vendors rv ON rv.id = q.rfq_vendor_id JOIN rfqs r ON r.id = rv.rfq_id "
        "JOIN tickets t ON t.id = r.ticket_id WHERE q.is_current AND q.status = 'needs_review' "
        "AND t.status NOT IN ('closed', 'cancelled')")) or 0
    s.invoices_needs_review = await session.scalar(text(
        "SELECT count(*) FROM invoices i JOIN tickets t ON t.id = i.ticket_id WHERE i.status = 'needs_review' "
        "AND t.status NOT IN ('closed', 'cancelled')")) or 0

    s.po_on_hold = dict.fromkeys(HOLD_REASONS, 0)
    rows = await session.execute(text(
        "SELECT po_hold_reason, count(*) FROM selections WHERE status = 'po_on_hold' GROUP BY 1"))
    for reason, n in rows:
        if reason in s.po_on_hold:
            s.po_on_hold[reason] = n

    s.open_exceptions = dict.fromkeys(EXCEPTION_KINDS, 0)
    rows = await session.execute(text("SELECT kind, count(*) FROM exceptions WHERE status = 'open' GROUP BY kind"))
    for kind, n in rows:
        if kind in s.open_exceptions:
            s.open_exceptions[kind] = n

    s.payments_due = await _payments_due(session)

    today = now.astimezone(IST).date()
    s.amount_paid = {}
    for window, days in PAID_WINDOWS.items():
        s.amount_paid[window] = Decimal(await session.scalar(text(
            "SELECT coalesce(sum(amount_paid), 0) FROM payments WHERE status = 'recorded' AND paid_on >= :start "
            "AND paid_on <= :today"), {"start": today - timedelta(days=days), "today": today}) or 0)

    s.budgets, s.budget_projects = await _budgets(session, settings.p2p_metrics_max_projects)
    return s


async def _payments_due(session: AsyncSession) -> dict[str, int]:
    """Open FTs that are ready to pay, by the same payment_state the app shows (payments.state_of)."""
    from app.models import Ticket
    from app.supervisor import payments as PAY
    from sqlalchemy import select
    out = dict.fromkeys(PAYMENT_STATES, 0)
    fts = (await session.scalars(select(Ticket).where(Ticket.ticket_type == "finance_tracking",
                                                      Ticket.status.not_in(("closed", "cancelled"))))).all()
    for ft in fts:
        ctx = await PAY.context(session, ft)
        if not ctx.ready:
            continue
        state = await PAY.state_of(session, ctx)
        if state in out:
            out[state] += 1
    return out


async def _budgets(session: AsyncSession, cap: int) -> tuple[dict[tuple[str, str], Decimal], int]:
    rows = (await session.execute(text(
        "SELECT p.project_code, b.amount, b.committed, b.spent FROM budgets b JOIN projects p ON p.id = b.project_id "
        "WHERE p.status = 'active' ORDER BY b.amount DESC, p.project_code"))).all()
    out: dict[tuple[str, str], Decimal] = {}
    for i, (code, amount, committed, spent) in enumerate(rows):
        values = {"amount": amount, "committed": committed, "spent": spent,
                  "available": amount - committed - spent}
        project = code if i < cap else OTHER
        for kind, value in values.items():
            out[(project, kind)] = out.get((project, kind), Decimal(0)) + Decimal(value)
    return out, len(rows)


# ---------------------------------------------------------------- the Prometheus side
def families(s: Snapshot | None, ok: bool, last_success: float | None):
    """Metric families for one scrape. A standby process (s is None and never led) yields nothing."""
    g = GaugeMetricFamily("ff_p2p_collector_ok", "1 when the last read of the P2P database worked")
    g.add_metric([], 1 if ok else 0)
    yield g
    if last_success is not None:
        g = GaugeMetricFamily("ff_p2p_collector_last_success_timestamp_seconds", "Time of the last good read")
        g.add_metric([], last_success)
        yield g
    if s is None:
        return
    g = GaugeMetricFamily("ff_p2p_open_tickets", "Open P2P tickets", labels=["type", "status", "assigned"])
    for (t, st, a), n in s.open_tickets.items():
        g.add_metric([t, st, a], n)
    yield g
    g = GaugeMetricFamily("ff_p2p_reminders_overdue", "Timers past due that the worker has not run yet",
                          labels=["kind"])
    for kind, n in s.reminders_overdue.items():
        g.add_metric([kind], n)
    yield g
    g = GaugeMetricFamily("ff_p2p_quotes_needs_review", "Current quotes on open RTs that need review")
    g.add_metric([], s.quotes_needs_review)
    yield g
    g = GaugeMetricFamily("ff_p2p_invoices_needs_review", "Invoices on open RTs that need review")
    g.add_metric([], s.invoices_needs_review)
    yield g
    g = GaugeMetricFamily("ff_p2p_po_on_hold", "Purchase orders on hold, by reason", labels=["reason"])
    for reason, n in s.po_on_hold.items():
        g.add_metric([reason], n)
    yield g
    g = GaugeMetricFamily("ff_p2p_open_exceptions", "Open exception (EX) tickets, by kind", labels=["kind"])
    for kind, n in s.open_exceptions.items():
        g.add_metric([kind], n)
    yield g
    g = GaugeMetricFamily("ff_p2p_payments_due", "Open FTs ready to pay, by payment state", labels=["state"])
    for state, n in s.payments_due.items():
        g.add_metric([state], n)
    yield g
    g = GaugeMetricFamily("ff_p2p_amount_paid_inr", "Amount paid (recorded payments, IST paid-on date)",
                          labels=["window"])
    for window, value in s.amount_paid.items():
        g.add_metric([window], float(value))
    yield g
    g = GaugeMetricFamily("ff_p2p_budget_inr", "Project budget in INR (active projects; the rest as 'other')",
                          labels=["project", "kind"])
    for (project, kind), value in s.budgets.items():
        g.add_metric([project, kind], float(value))
    yield g
    g = GaugeMetricFamily("ff_p2p_budget_projects", "Active projects with a budget (all, before the cap)")
    g.add_metric([], s.budget_projects)
    yield g


class P2PCollector:
    """Holds the snapshot and the leader lock. One instance per process (start() in main.py's lifespan)."""

    def __init__(self, engine: AsyncEngine, settings: Settings) -> None:
        self.engine, self.settings = engine, settings
        self.snapshot: Snapshot | None = None
        self.ok = False
        self.last_success: float | None = None
        self._lock_conn: AsyncConnection | None = None
        self._task: asyncio.Task | None = None

    @property
    def leader(self) -> bool:
        return self._lock_conn is not None

    # -- prometheus_client calls this on every scrape (sync, no database)
    def collect(self):
        if not self.leader and self.snapshot is None:
            return               # standby: no P2P gauges at all (a gap, never a double count)
        yield from families(self.snapshot, self.ok, self.last_success)

    def describe(self):
        return []                # no fixed description: registering never calls collect()

    async def try_lead(self) -> bool:
        """Take the advisory lock on one dedicated connection. A lost connection releases it."""
        if self._lock_conn is not None:
            try:
                await self._lock_conn.execute(text("SELECT 1"))
                return True
            except Exception:
                await self._drop_lock()
        conn = await self.engine.connect()
        try:
            got = await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY})
            await conn.commit()          # the session lock stays after the transaction ends
        except Exception:
            await conn.close()
            raise
        if got:
            self._lock_conn = conn
            return True
        await conn.close()
        self.snapshot = None             # someone else leads: export nothing
        return False

    async def _drop_lock(self) -> None:
        conn, self._lock_conn = self._lock_conn, None
        if conn is not None:
            try:
                await conn.close()
            except Exception:
                pass

    async def refresh(self) -> None:
        """One refresh; never raises."""
        try:
            if not await self.try_lead():
                return
            async with AsyncSession(self.engine) as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                snap = await snapshot(session, self.settings)
                await session.rollback()
            self.snapshot, self.ok, self.last_success = snap, True, time.time()
        except Exception as exc:          # keep the old snapshot, say so
            self.ok = False
            log.warning("p2p_metrics_refresh_failed", extra={"error_type": type(exc).__name__})

    async def _loop(self) -> None:
        while True:
            await self.refresh()
            await asyncio.sleep(self.settings.p2p_metrics_refresh_seconds)

    async def start(self) -> None:
        await self.refresh()
        log.info("p2p_metrics_collector_started", extra={"mode": "leader" if self.leader else "standby",
                                                         "pid": os.getpid()})
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self._drop_lock()


_registered: P2PCollector | None = None


def register(collector: P2PCollector) -> None:
    """Put the collector on the default registry once (tests may build several; only one is registered)."""
    global _registered
    if _registered is not None:
        REGISTRY.unregister(_registered)
    REGISTRY.register(collector)
    _registered = collector


def unregister() -> None:
    global _registered
    if _registered is not None:
        REGISTRY.unregister(_registered)
        _registered = None
