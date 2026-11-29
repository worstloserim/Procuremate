"""C3: PO versions (owner decisions 29 Nov; P2P_DESIGN.md section 4 stage 8 "amendments"). Plain rules, no AI.

  amend()        the ASSIGNED finance agent amends a PO before any invoice or delivery record exists:
                   - Deliver by (on/after the PO date, today or later in IST),
                   - quantity DOWN (0 < new < current),
                   - delivery address (free text).
                 No price, GST, vendor or item change. No new partner approval (owner answer 1).
                 The purchase_orders row and po_lines are updated IN PLACE (they are always the current version;
                 match, delivery and payment read them). Every version is kept in po_versions: Rev 0 (the
                 original) is written at the first amendment, then Rev n with what changed and the reason.
                 Copies kept elsewhere (owner addition 2): only budgets.committed holds its own copy of the PO
                 amount; it moves by the difference in the same transaction. Requisition lines stay as history
                 (owner answer 4); selection amounts are the finalised quote (history).
                 Only a Deliver by change resets the vendor's date status and the 24 h / 48 h PO timers (answer 2).
                 A new PDF (Rev n) is stored and emailed to the vendor (agent in CC); the old files stay.
                 Retry safe: the same X-Request-ID returns the same version.
  can_amend()    (bool, why_not) for the PO panel.
Lock order: PO -> RT ticket -> budget (as payments.py). Nothing here commits.
"""
import hashlib
import logging
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from ff_observability.request_id import get_request_id
from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.core.wiring import get_store
from app.documents.po_pdf import PoDocument, PoLineDoc, render_po_pdf
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import (DeliveryConfirmation, DeliveryRound, Invoice, PoLine, PoVersion, Project, PurchaseOrder,
                        Reminder, Ticket, Vendor)
from app.settings import Settings, get_settings
from app.supervisor.rfq import IST, _agent, hour_length
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.po_amend")

MAX_REASON = 500
MAX_ADDRESS = 500
PO_TIMERS = ("po_vendor_reminder", "po_agent_alert")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _day(d: date) -> str:
    return d.strftime("%d %b %Y").lstrip("0")


def _qty(value: Decimal) -> str:
    text = f"{Decimal(value).normalize():f}"
    return text


# ---------------------------------------------------------------- may it be amended?
async def can_amend(session: AsyncSession, po: PurchaseOrder, ticket: Ticket) -> tuple[bool, str | None]:
    if ticket.status in T.CLOSED:
        return False, f"The ticket is {ticket.status}."
    if po.status != "sent":
        return False, "The purchase order is not open."
    if await session.scalar(select(exists().where(Invoice.po_id == po.id))):
        return False, "An invoice is already received for this PO."
    delivered = (await session.scalar(select(exists().where(DeliveryRound.ticket_id == ticket.id)))
                 or await session.scalar(select(exists().where(DeliveryConfirmation.ticket_id == ticket.id))))
    if delivered:                                          # owner addition 1
        return False, "Delivery is already recorded."
    return True, None


# ---------------------------------------------------------------- snapshot and document
async def _lines(session: AsyncSession, po: PurchaseOrder, *, lock: bool = False) -> list[PoLine]:
    query = select(PoLine).where(PoLine.po_id == po.id).order_by(PoLine.line_no)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list((await session.scalars(query)).all())


def snapshot(po: PurchaseOrder, lines: list[PoLine]) -> dict:
    """The version as it was: header and lines (strings for money and dates). The address is part of the record."""
    return {"po_number": po.po_number, "revision": po.revision, "po_date": po.po_date.isoformat(),
            "deliver_by": po.deliver_by.isoformat(), "delivery_address": po.delivery_address,
            "amount_excl_gst": str(po.amount_excl_gst), "gst_amount": str(po.gst_amount),
            "total_incl_gst": str(po.total_incl_gst), "delivery_days": po.delivery_days,
            "lines": [{"line_no": ln.line_no, "item_code": ln.item_code, "description": ln.description,
                       "quantity": str(ln.quantity), "unit": ln.unit, "unit_price": str(ln.unit_price),
                       "gst_percent": str(ln.gst_percent), "amount_excl_gst": str(ln.amount_excl_gst),
                       "gst_amount": str(ln.gst_amount), "total_incl_gst": str(ln.total_incl_gst)}
                      for ln in lines]}


def document(po: PoVersion | PurchaseOrder, lines: list[PoLine], ticket: Ticket, *, note: str | None = None
             ) -> PoDocument:
    return PoDocument(
        po_number=po.po_number, po_date=po.po_date, ticket_number=ticket.ticket_number, company=po.company,
        delivery_address=po.delivery_address, vendor=po.vendor,
        lines=[PoLineDoc(description=ln.description, item_code=ln.item_code, quantity=ln.quantity, unit=ln.unit,
                         unit_price=ln.unit_price, gst_percent=ln.gst_percent, amount_excl_gst=ln.amount_excl_gst,
                         gst_amount=ln.gst_amount, total_incl_gst=ln.total_incl_gst) for ln in lines],
        amount_excl_gst=po.amount_excl_gst, gst_amount=po.gst_amount, total_incl_gst=po.total_incl_gst,
        payment_terms=po.payment_terms, delivery_days=po.delivery_days, deliver_by=po.deliver_by,
        requested_by=po.requested_by, penalty_pct_per_day=po.penalty_pct_per_day, max_penalty_pct=po.max_penalty_pct,
        grace_days=po.grace_days, penalty_source=po.penalty_source,
        reference=f"{po.po_number} / {ticket.ticket_number}", revision=po.revision, amendment_note=note)


# ---------------------------------------------------------------- input
def _reason(reason: str | None) -> str:
    reason = " ".join((reason or "").split())
    if not reason or len(reason) > MAX_REASON:
        raise PurchaseError(422, "reason_required", f"Give a reason (at most {MAX_REASON} characters).")
    return reason


def _quantity(value, current: Decimal) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        qty = Decimal(str(value))
    except InvalidOperation:
        raise PurchaseError(422, "quantity_invalid", "The quantity must be a number.") from None
    if qty == current:
        return None
    if qty <= 0 or qty > current or qty != qty.quantize(Decimal("0.001")):
        raise PurchaseError(422, "quantity_not_lower",
                            f"The quantity can only go down: more than 0 and less than {_qty(current)}.")
    return qty.quantize(Decimal("0.001"))      # the stored form (numeric 12,3), the same in every snapshot


def _deliver_by(value, po: PurchaseOrder, today: date) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            raise PurchaseError(422, "date_invalid", "The Deliver by date is not a date.") from None
    if value == po.deliver_by:
        return None
    if value < po.po_date or value < today:
        raise PurchaseError(422, "date_too_early", "Deliver by must be today or later, and not before the PO date.")
    return value


def _address(value, po: PurchaseOrder) -> str | None:
    if value in (None, ""):
        return None
    text = " ".join(str(value).split())
    if not text or len(text) > MAX_ADDRESS:
        raise PurchaseError(422, "address_invalid", f"The delivery address must be 1 to {MAX_ADDRESS} characters.")
    return None if text == po.delivery_address else text


# ---------------------------------------------------------------- amend
async def amend(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, body: dict, *,
                now: datetime | None = None, settings: Settings | None = None,
                request_id: str | None = None) -> dict:
    from app.supervisor import finalise as FIN
    from app.supervisor.purchase_order import amounts, lock_budget
    settings, now = settings or get_settings(), now or _now()
    request_id = request_id if request_id is not None else get_request_id()
    request_id = None if request_id in (None, "", "-") else request_id
    if request_id:                                         # rule 12: the same request again -> the same version
        done = await session.scalar(select(PoVersion).where(PoVersion.request_id == request_id))
        if done is not None:
            po = await session.get(PurchaseOrder, done.po_id)
            return {"action": "unchanged", "po_number": po.po_number, "revision": done.revision,
                    "changes": done.changes}
    forbidden = {"unit_price", "price", "gst_percent", "vendor", "vendor_code", "item", "item_code"} & set(body)
    if forbidden:
        raise PurchaseError(422, "not_amendable", "Only Deliver by, a lower quantity and the delivery address can "
                                                  "be amended; prices, GST, vendor and item cannot.")
    reason = _reason(body.get("reason"))

    ticket = await V.get_ticket(session, number)
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id).with_for_update()
                              .execution_options(populate_existing=True))          # 1. PO
    if po is None:
        raise PurchaseError(404, "po_not_found", f"{number} has no purchase order.")
    ticket = await V.get_ticket(session, number, lock=True)                          # 2. RT
    FIN._assigned_only(ticket, agent_id)
    ok, why_not = await can_amend(session, po, ticket)
    if not ok:
        raise PurchaseError(409, "po_not_amendable", why_not)
    lines = await _lines(session, po, lock=True)
    line = lines[0]
    today = now.astimezone(IST).date()
    new_date = _deliver_by(body.get("deliver_by"), po, today)
    new_qty = _quantity(body.get("quantity"), line.quantity)
    new_address = _address(body.get("delivery_address"), po)
    if new_date is None and new_qty is None and new_address is None:
        raise PurchaseError(422, "nothing_changed", "Change Deliver by, the quantity or the delivery address.")

    # 3. Rev 0 is kept before the first change (the original as it was sent)
    if po.revision == 0:
        session.add(PoVersion(po_id=po.id, revision=0, snapshot=snapshot(po, lines), changes=[], reason=None,
                              pdf_storage_key=po.pdf_storage_key, pdf_sha256=po.pdf_sha256,
                              pdf_size_bytes=po.pdf_size_bytes, email_id=po.email_id, amended_by=po.raised_by,
                              created_at=po.created_at))
    changes: list[dict] = []
    old_excl = po.amount_excl_gst
    if new_date is not None:
        changes.append({"field": "deliver_by", "old": po.deliver_by.isoformat(), "new": new_date.isoformat()})
        po.deliver_by = new_date
    if new_qty is not None:
        changes.append({"field": "quantity", "old": str(line.quantity), "new": str(new_qty)})
        excl, gst, total = amounts(line.unit_price, new_qty, line.gst_percent)
        line.quantity, line.amount_excl_gst, line.gst_amount, line.total_incl_gst = new_qty, excl, gst, total
        po.amount_excl_gst = sum((ln.amount_excl_gst for ln in lines), Decimal("0.00"))
        po.gst_amount = sum((ln.gst_amount for ln in lines), Decimal("0.00"))
        po.total_incl_gst = sum((ln.total_incl_gst for ln in lines), Decimal("0.00"))
    if new_address is not None:
        changes.append({"field": "delivery_address", "old": po.delivery_address, "new": new_address})
        po.delivery_address = new_address
    po.revision += 1

    # 4. the only stored copy of the PO amount elsewhere: budgets.committed (lock 3, the budget row)
    project = await session.get(Project, po.project_id)
    released = old_excl - po.amount_excl_gst
    committed_before = committed_after = None
    budget = (await lock_budget(session, project, Decimal("0")))[0] if released else None
    if budget is not None:
        committed_before = budget.committed
        budget.committed = max(Decimal("0.00"), budget.committed - released)
        committed_after, budget.updated_at = budget.committed, now

    # 5. the new PDF (Rev n) and the email to the vendor (agent in CC)
    what = change_text(changes, line.unit)
    note = f"Amendment {po.revision}: {what}. Reason: {F.mask_text(reason)}. Replaces Rev {po.revision - 1}."
    pdf = render_po_pdf(document(po, lines, ticket, note=note))
    sha = hashlib.sha256(pdf).hexdigest()
    key = f"po/{ticket.ticket_number}/{sha}.pdf"
    await get_store().put(key, pdf)
    po.pdf_storage_key, po.pdf_sha256, po.pdf_size_bytes = key, sha, len(pdf)
    vendor = await session.get(Vendor, po.vendor_id)
    agent = await _agent(identity, ticket)
    shown = f"{po.po_number} Rev {po.revision}"
    reference = f"{po.po_number} / {ticket.ticket_number}"
    body_text = "\n".join([
        f"Dear {vendor.name},", "",
        f"Our purchase order {po.po_number} is amended. The attached {shown} replaces Rev {po.revision - 1}.",
        f"What changed: {what}.", "",
        f"Total now: INR {CHECK.inr(po.total_incl_gst).removeprefix('₹')} including GST "
        f"(INR {CHECK.inr(po.amount_excl_gst).removeprefix('₹')} excluding GST). Prices are unchanged.",
        (f"Please confirm the new delivery date by replying with the reference \"{reference}\" in the subject."
         if new_date else f"Please reply with the reference \"{reference}\" in the subject if anything is unclear."),
        "", "Thank you,", "ProcureMate (on behalf of the finance team)"])
    message = await MAIL.send(session, kind="po_amended", to=[], vendor=vendor, cc=[agent] if agent else [],
                              subject=f"{reference} (amended, Rev {po.revision})", body=body_text, ticket=ticket,
                              attachments=[{"file_name": f"{po.po_number.replace('/', '-')}-Rev{po.revision}.pdf",
                                            "content_type": "application/pdf", "size_bytes": len(pdf),
                                            "sha256": sha, "storage_key": key, "pages": None}])
    po.email_id = message.id
    session.add(PoVersion(po_id=po.id, revision=po.revision, request_id=request_id, snapshot=snapshot(po, lines),
                          changes=changes, reason=F.mask_text(reason), pdf_storage_key=key, pdf_sha256=sha,
                          pdf_size_bytes=len(pdf), email_id=message.id, amended_by=str(agent_id), created_at=now))

    # 6. a new Deliver by: the vendor confirms again, the PO timers start again (owner answer 2)
    timers = 0
    if new_date is not None:
        stopped = await session.execute(update(Reminder).where(Reminder.po_id == po.id, Reminder.status == "due",
                                                               Reminder.kind.in_(PO_TIMERS))
                                        .values(status="cancelled", done_at=now))
        timers = stopped.rowcount or 0
        po.delivery_date_status, po.vendor_delivery_date, po.date_confirmed_at, po.date_set_by = (
            "waiting", None, None, None)
        hour = hour_length(settings)
        session.add_all([Reminder(kind="po_vendor_reminder", ticket_id=ticket.id, po_id=po.id, seq=1,
                                  due_at=now + settings.po_date_reminder_hours * hour),
                         Reminder(kind="po_agent_alert", ticket_id=ticket.id, po_id=po.id, seq=1,
                                  due_at=now + settings.po_date_agent_hours * hour)])

    # 7. notes, trace, event (the address text is never in the event or the customer note)
    budget_line = (f" {CHECK.inr(released)} released from committed on project {project.project_code}."
                   if released else "")
    await T.add_note(session, ticket, "work", f"Purchase order amended to {shown} by the finance agent: {what}. "
                                              f"Reason: {reason}.{budget_line} The vendor is emailed the new PDF.",
                     author_id=str(agent_id), author_type="person", on_behalf_of=ticket.requester_id)
    await T.add_note(session, ticket, "customer", requester_text(ticket, changes, line.unit),
                     author_id=str(agent_id), author_type="person", on_behalf_of=ticket.requester_id)
    public = [{"field": c["field"]} if c["field"] == "delivery_address" else c for c in changes]
    trace = await record_trace(
        session, kind="po_amended", trigger="agent_request",
        context={"ticket": ticket.ticket_number, "po_number": po.po_number, "revision": po.revision},
        proposal={"changes": public},
        resolution={"revision": po.revision, "reason": F.mask_text(reason),
                    "amount_excl_gst": str(po.amount_excl_gst)},
        decided_by=str(agent_id), decided_by_type="person",
        links=[("ticket", ticket.ticket_number), ("vendor", vendor.vendor_code), ("project", project.project_code)])
    publish(session, "p2p.po_amended", ticket_number=ticket.ticket_number, po_number=po.po_number,
            po_id=str(po.id), revision=po.revision, fields=[c["field"] for c in changes], changes=public,
            amount_excl_gst=str(po.amount_excl_gst), total_incl_gst=str(po.total_incl_gst),
            committed_before=str(committed_before) if committed_before is not None else None,
            committed_after=str(committed_after) if committed_after is not None else None,
            project_code=project.project_code, vendor_code=vendor.vendor_code, pdf_sha256=sha,
            message_id=message.message_id, reset_timers=new_date is not None, cancelled_timers=timers,
            reason=F.mask_text(reason), by=str(agent_id), trace_id=str(trace.id))
    log.info("po_amended", extra={"ticket": ticket.ticket_number, "revision": po.revision})
    await session.flush()
    return {"action": "amended", "po_number": po.po_number, "revision": po.revision, "changes": public,
            "amount_excl_gst": str(po.amount_excl_gst), "total_incl_gst": str(po.total_incl_gst)}


def change_text(changes: list[dict], unit: str) -> str:
    parts = []
    for c in changes:
        if c["field"] == "deliver_by":
            parts.append(f"Deliver by {_day(date.fromisoformat(c['old']))} -> {_day(date.fromisoformat(c['new']))}")
        elif c["field"] == "quantity":
            parts.append(f"quantity {_qty(Decimal(c['old']))} -> {_qty(Decimal(c['new']))} {unit}")
        else:
            parts.append("delivery address changed")
    return "; ".join(parts)


def requester_text(ticket: Ticket, changes: list[dict], unit: str) -> str:
    parts = []
    for c in changes:
        if c["field"] == "deliver_by":
            parts.append(f"the delivery is now expected by {_day(date.fromisoformat(c['new']))}")
        elif c["field"] == "quantity":
            parts.append(f"the quantity is now {_qty(Decimal(c['new']))} {unit}")
        else:
            parts.append("the delivery address was updated")
    return f"The purchase order for your request {ticket.ticket_number} was amended: {'; '.join(parts)}."


# ---------------------------------------------------------------- views (finance agents)
async def versions(session: AsyncSession, po: PurchaseOrder) -> list[dict]:
    rows = (await session.scalars(select(PoVersion).where(PoVersion.po_id == po.id)
                                  .order_by(PoVersion.revision.desc()))).all()
    return [{"revision": v.revision, "created_at": v.created_at.isoformat() if v.created_at else None,
             "amended_by": v.amended_by, "reason": v.reason,
             "changes": [{"field": c["field"]} if c["field"] == "delivery_address" else c for c in v.changes],
             "deliver_by": v.snapshot.get("deliver_by"), "amount_excl_gst": v.snapshot.get("amount_excl_gst"),
             "quantity": (v.snapshot.get("lines") or [{}])[0].get("quantity"),
             "current": v.revision == po.revision} for v in rows]


async def version_pdf(session: AsyncSession, po: PurchaseOrder, revision: int) -> tuple[str, str]:
    """(storage key, file name) of one version's PDF."""
    if revision == po.revision:
        key = po.pdf_storage_key
    else:
        v = await session.scalar(select(PoVersion).where(PoVersion.po_id == po.id, PoVersion.revision == revision))
        if v is None:
            raise PurchaseError(404, "version_not_found", f"{po.po_number} has no Rev {revision}.")
        key = v.pdf_storage_key
    suffix = f"-Rev{revision}" if revision else ""
    return key, f"{po.po_number.replace('/', '-')}{suffix}.pdf"
