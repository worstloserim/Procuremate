"""C2: read-only search over P2P's own outbox_events for the auditor (owner decision 29 Nov, option A).

The Audit service (DESIGN.md section 13) is still planned; until it exists, P2P keeps every outbox event and this
search reads them in place (no cross-service database access, rule 1). Rule: no P2P outbox purge may be added
before the Audit service exists (P2P_DESIGN.md section 13).

Filters (AND): ticket (and its family RT/PT/FT/EX), PO number, vendor code, project code, person (a user id found
anywhere in the payload), IST date range, event type. Newest first, cursor before_id.
Masking on the way out: payloads are masked when written, and masked again here so an old row never shows an
email, phone, PAN, GSTIN or account number. Read only: no writes, no outbox event.
"""
import csv
import io
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import String, and_, cast, false, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context.builder import _family
from app.masterdata import fields as F
from app.models import OutboxEvent, PurchaseOrder, Requisition, Ticket
from app.supervisor.rfq import IST
from app.tickets.views import normalise_number

PAGE_SIZE = 100
MAX_PAGE = 200
CSV_LIMIT = 10_000
FILTERS = ("ticket", "po", "vendor", "project", "person", "date_from", "date_to", "event_type")
CSV_COLUMNS = ("id", "occurred_at_ist", "event_type", "ticket_number", "request_id", "payload")

_HIDDEN_KEYS = re.compile(r"email|address|phone|mobile|account|ifsc", re.I)
_ID_KEYS = re.compile(r"(^|_)(pan|gstin)($|_)", re.I)
_LONG_DIGITS = re.compile(r"\b\d{9,18}\b")          # bank account numbers (phones are masked by mask_text)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?")


@dataclass
class Filters:
    ticket: str | None = None
    po: str | None = None
    vendor: str | None = None
    project: str | None = None
    person: uuid.UUID | None = None
    date_from: date | None = None
    date_to: date | None = None
    event_type: str | None = None

    def used(self) -> list[str]:
        """Filter NAMES only (the audit_search log never carries values)."""
        return [name for name in FILTERS if getattr(self, name) not in (None, "")]


# ---------------------------------------------------------------- masking
def mask_value(key: str, value):
    if isinstance(value, dict):
        return {k: mask_value(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_value(key, v) for v in value]
    if not isinstance(value, str):
        return value
    if _ISO_DATE.fullmatch(value):        # C4 fix: a date like 2026-12-20 is not a phone number
        return value
    if _HIDDEN_KEYS.search(key or ""):
        return "[hidden]"
    if _ID_KEYS.search(key or ""):
        return F.mask_id(value)
    text = F.mask_text(value)
    return _LONG_DIGITS.sub(lambda m: F.mask_id(m.group()), text)


def masked(payload: dict | None) -> dict:
    return mask_value("", payload or {})


# ---------------------------------------------------------------- query
def _day_start(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=IST)


async def _ticket_numbers(session: AsyncSession, f: Filters) -> list[str] | None:
    """The ticket numbers the ticket / PO / project filters point to (None = that filter is not used)."""
    sets: list[set[str]] = []
    if f.ticket:
        number = normalise_number(f.ticket)
        ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == number)) if number else None
        sets.append(set(await _family(session, ticket)) if ticket else {number or f.ticket.strip().upper()})
    if f.po:
        owner = await session.scalar(select(Ticket.ticket_number).join(PurchaseOrder, PurchaseOrder.ticket_id ==
                                                                       Ticket.id)
                                     .where(PurchaseOrder.po_number == f.po.strip()))
        if owner:
            ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == owner))
            sets.append(set(await _family(session, ticket)))
        else:
            sets.append(set())
    if f.project:
        rows = (await session.scalars(select(Ticket.ticket_number).join(Requisition,
                                                                        Requisition.id == Ticket.requisition_id)
                                      .where(Requisition.project_id.in_(
                                          select(_project_id(f.project.strip())))))).all()
        sets.append(set(rows))
    if not sets:
        return None
    return sorted(set.intersection(*sets)) if len(sets) > 1 else sorted(sets[0])


def _project_id(code: str):
    from app.models import Project
    return select(Project.id).where(Project.project_code == code).scalar_subquery()


def _payload(key: str):
    return OutboxEvent.payload[key].astext


async def build_query(session: AsyncSession, f: Filters):
    query = select(OutboxEvent)
    numbers = await _ticket_numbers(session, f)
    if numbers is not None:
        by_ticket = _payload("ticket_number").in_(numbers) if numbers else false()
        extra = []
        if f.po:            # events that name the PO but no ticket
            extra.append(_payload("po_number") == f.po.strip())
        if f.project:
            extra.append(_payload("project_code") == f.project.strip())
        query = query.where(or_(by_ticket, *extra))
    if f.vendor:
        code = f.vendor.strip().upper()
        query = query.where(or_(_payload("vendor_code") == code, _payload("old_vendor_code") == code,
                                and_(_payload("code") == code, _payload("entity").in_(("vendor", "vendors")))))
    if f.person:
        query = query.where(cast(OutboxEvent.payload, String).contains(str(f.person)))
    if f.date_from:
        query = query.where(OutboxEvent.occurred_at >= _day_start(f.date_from))
    if f.date_to:
        query = query.where(OutboxEvent.occurred_at < _day_start(f.date_to + timedelta(days=1)))
    if f.event_type:
        query = query.where(OutboxEvent.event_type == f.event_type.strip())
    return query


def row_view(e: OutboxEvent) -> dict:
    payload = masked(e.payload)
    return {"id": e.id, "event_id": str(e.event_id), "event_type": e.event_type,
            "occurred_at": e.occurred_at.isoformat() if e.occurred_at else None,
            "ticket_number": payload.get("ticket_number"), "request_id": e.request_id, "payload": payload}


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def people_in(rows: list[dict]) -> set[str]:
    found: set[str] = set()
    for row in rows:
        found.update(_UUID.findall(json.dumps(row["payload"])))
    return found


async def search(session: AsyncSession, f: Filters, *, before_id: int | None = None,
                 limit: int = PAGE_SIZE) -> dict:
    query = await build_query(session, f)
    if before_id is not None:
        query = query.where(OutboxEvent.id < before_id)
    limit = max(1, min(limit, MAX_PAGE))
    events = (await session.scalars(query.order_by(OutboxEvent.id.desc()).limit(limit + 1))).all()
    rows = [row_view(e) for e in events[:limit]]
    return {"events": rows, "next_before_id": rows[-1]["id"] if len(events) > limit else None}


# ---------------------------------------------------------------- CSV
def safe_cell(value) -> str:
    """Formula injection: a cell that starts with = + - @ tab or CR gets a leading apostrophe (owner, 29 Nov)."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


async def csv_text(session: AsyncSession, f: Filters) -> tuple[str, int]:
    query = await build_query(session, f)
    events = (await session.scalars(query.order_by(OutboxEvent.id.desc()).limit(CSV_LIMIT))).all()
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for e in events:
        row = row_view(e)
        when = e.occurred_at.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S") if e.occurred_at else ""
        writer.writerow([safe_cell(v) for v in (row["id"], when, row["event_type"], row["ticket_number"],
                                                row["request_id"],
                                                json.dumps(row["payload"], ensure_ascii=False, sort_keys=True))])
    return out.getvalue(), len(events)
