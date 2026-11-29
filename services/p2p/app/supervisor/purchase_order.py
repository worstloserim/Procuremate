"""Supervisor, stage 8 part 1: the purchase order (docs/P2P_DESIGN.md sections 3, 4 stage 8, 12, 13; Batch P2.4,
owner decisions 28 Nov). Plain rules, no AI: the bot never approves, selects or pays (section 10).

  raise_po()   called by finalise._ready() in the SAME transaction as the step that made the selection
               ready_for_po (finalise, round-2 approval, "Check budget again"), and by retry().
               1. Holds (selection po_on_hold + reason, work note, one agent email): quote_expired (Q5, the fresh
                  RFQ comes in P2.5), vendor_inactive, no_quote_email, company_details_missing,
                  penalty_terms_missing.
               2. Budget: the project's budget row is locked FOR UPDATE (the same row Data admin's set_budget
                  locks) and available = amount - spent - committed is checked again (excl. GST). committed
                  already holds every open PO, because each PO adds to it under this lock. Short ->
                  on_hold_budget as in stage 7 ("Check budget again").
               3. The number from the gapless counter (po_counters row locked, +1; a rollback undoes it).
               4. The PO row and line with COPIES of company, vendor, address and penalty terms; committed += the
                  amount excl. GST; the PDF in the file store; the email to the vendor (agent in CC, PDF attached);
                  one work note and one customer note; the quote_validity timer stops.
               Raising again returns the same PO (purchase_orders.selection_id is UNIQUE, rule 12).
  retry()      "Raise PO again" (owner decision Q7): the assigned agent only, after fixing what held it; runs
               every check again, the budget lock included. Also raises POs for selections that reached
               ready_for_po before this batch.

Dates (owner decisions 28 Nov): PO date = today in India (IST). Deliver by = PO date + the quoted delivery days
(Q2); the need-by date is printed as "Requested by". The penalty counts from the day after Deliver by + grace
days (Q3); the amount is worked out at payment (Phase 4). No decision trace: section 10 does not list the PO,
and it is a fixed rule, not a decision.
Lock order: rfq -> selection -> ticket -> budget -> po_counters (as finalise.py). Nothing here commits.
"""
import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.core.wiring import get_store
from app.documents.po_pdf import PoDocument, PoLineDoc, render_po_pdf
from app.events.publisher import publish
from app.masterdata import fields as F
from app.masterdata import service as S
from app.masterdata import settings_data as C
from app.models import (Item, PoCounter, PoLine, Project, PurchaseOrder, QuoteField, Reminder, Requisition,
                        RequisitionLine, Rfq, Selection, Ticket, Vendor)
from app.settings import Settings, get_settings
from app.supervisor import fresh_rfq as FRESH
from app.supervisor.rfq import IST, _agent, hour_length, latest_rfq, shown
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.po")

CENT = Decimal("0.01")
TOTAL_NOTE_LIMIT = Decimal("1.00")          # owner addition 2: PO total vs the quote's total, more than Rs 1
CAN_RAISE = ("ready_for_po", "po_on_hold")
HOLD_TEXT = {
    "quote_expired": "the chosen quote expired on {expired}; a fresh RFQ comes with a later batch (P2.5), until then "
                     "ask the vendor to confirm the price again",
    "vendor_inactive": "vendor {vendor} is inactive in Data admin > Vendors",
    "no_quote_email": "vendor {vendor} has no quote email in Data admin > Vendors",
    "company_details_missing": "the company legal name, GSTIN or billing address is missing in Data admin > Company",
    "penalty_terms_missing": "there are no penalty terms for this vendor and no company default in Data admin > "
                             "Penalty terms",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def india_date(now: datetime):
    """The PO date is the date in India: 31 Mar 19:00 UTC is already 1 April IST (a new financial year)."""
    return now.astimezone(IST).date()


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def amounts(unit_price: Decimal, quantity: Decimal, gst_percent: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """(excl. GST, GST, incl. GST) as printed on the PO: unit price x quantity, then GST on that."""
    excl = _money(unit_price * quantity)
    gst = _money(excl * gst_percent / 100)
    return excl, gst, excl + gst


async def lock_budget(session: AsyncSession, project: Project, amount: Decimal):
    """Lock the budget row FOR UPDATE first, then compute available = amount - spent - committed from the locked
    row. Returns (budget row or None, CHECK.BudgetResult). The lock is held until the caller's commit."""
    budget = await S.get_budget(session, project.id, lock=True)
    available = (budget.amount - budget.spent - budget.committed) if budget else Decimal("0.00")
    shortfall = max(amount - available, Decimal("0.00"))
    return budget, CHECK.BudgetResult(shortfall == 0, available, shortfall)


async def get_po(session: AsyncSession, ticket: Ticket) -> PurchaseOrder | None:
    return await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id))


async def next_number(session: AsyncSession, fmt: str, on) -> str:
    """The gapless counter: one po_counters row per printed prefix, locked until commit. A rollback undoes the +1,
    so a number is never skipped; with {FY} in the format the count starts again at 1 on 1 April."""
    prefix = F.po_prefix(fmt, on)
    await session.execute(text("INSERT INTO po_counters (prefix, last_seq) VALUES (:p, 0) ON CONFLICT DO NOTHING"),
                          {"p": prefix})
    counter = await session.scalar(select(PoCounter).where(PoCounter.prefix == prefix).with_for_update()
                                   .execution_options(populate_existing=True))
    counter.last_seq += 1
    counter.updated_at = _now()
    return F.po_number(fmt, counter.last_seq, on)


# ---------------------------------------------------------------- holds
async def _hold(session: AsyncSession, identity: IdentityClient, s: Selection, ticket: Ticket, reason: str,
                detail: str, now: datetime) -> str:
    """The PO waits for a person. Note and email once per reason (a retry that fails the same way only adds the
    audit event)."""
    first = not (s.status == "po_on_hold" and s.po_hold_reason == reason)
    s.status, s.po_hold_reason, s.updated_at = "po_on_hold", reason, now
    if first:
        text_ = (f"Purchase order for {ticket.ticket_number} is on hold: {detail}. Fix it, then press Raise PO again "
                 "on the ticket.")
        await T.add_note(session, ticket, "work", text_, author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        agent = await _agent(identity, ticket)
        if agent:
            await MAIL.send(session, kind="po_on_hold", to=[agent],
                            subject=f"{ticket.ticket_number}: purchase order on hold", body=text_, ticket=ticket)
    publish(session, "p2p.po_on_hold", ticket_number=ticket.ticket_number, reason=reason, first=first)
    log.info("po_on_hold", extra={"ticket": ticket.ticket_number, "reason": reason})
    return "po_on_hold"


async def _quote_values(session: AsyncSession, quote_id: uuid.UUID) -> dict:
    return {f.field: f.value for f in (await session.scalars(
        select(QuoteField).where(QuoteField.quote_id == quote_id))).all()}


def _company_ok(company: dict | None) -> bool:
    return bool(company) and all((company.get(k) or "").strip() for k in ("legal_name", "gstin", "billing_address"))


# ---------------------------------------------------------------- raise
async def raise_po(session: AsyncSession, identity: IdentityClient, s: Selection, ticket: Ticket, req: Requisition,
                   now: datetime, settings: Settings | None = None, *, by: str = T.BOT,
                   customer_note: bool = True) -> str:
    """Returns po_raised | po_on_hold | on_hold_budget. The caller holds the rfq, selection and ticket locks.
    customer_note=False: the caller's own note says it (a round-2 approval: "approved ... the purchase order has
    been raised")."""
    from app.supervisor import finalise as FIN        # finalise imports this module

    settings = settings or get_settings()
    if await session.scalar(select(PurchaseOrder.id).where(PurchaseOrder.selection_id == s.id)) is not None:
        return "po_raised"                              # rule 12: the same PO
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {ticket.ticket_number} is {ticket.status}.")
    vendor = await session.get(Vendor, s.vendor_id)
    values = await _quote_values(session, s.chosen_quote_id)
    company = await C.get_value(session, C.COMPANY)
    terms = await S.terms_for_vendor(session, vendor.id)

    # 1. holds that need a person (nothing is numbered or committed)
    vendor_text = f"{vendor.vendor_code} ({vendor.name})"
    if s.quote_expires_at is not None and s.quote_expires_at <= now:
        # P2.5 (owner decision Q7): no hold any more; fresh quotes are requested at once (RFQ round n+1)
        return await FRESH.start(session, identity, s, ticket, req, now, settings, trigger="po_due",
                                 customer_note=customer_note)
    if vendor.status != "active":
        return await _hold(session, identity, s, ticket, "vendor_inactive",
                           HOLD_TEXT["vendor_inactive"].format(vendor=vendor_text), now)
    if not vendor.quote_email:
        return await _hold(session, identity, s, ticket, "no_quote_email",
                           HOLD_TEXT["no_quote_email"].format(vendor=vendor_text), now)
    if not _company_ok(company):
        return await _hold(session, identity, s, ticket, "company_details_missing",
                           HOLD_TEXT["company_details_missing"], now)
    if terms is None or terms.status != "active":
        return await _hold(session, identity, s, ticket, "penalty_terms_missing",
                           HOLD_TEXT["penalty_terms_missing"], now)

    # 2. budget: FIRST lock the project's budget row (FOR UPDATE, held until commit), THEN compute available from
    #    that locked row, and (step 4) add to committed in the same transaction. A second PO on the same project
    #    waits here until this transaction ends, so it always sees this PO in committed.
    project = await session.get(Project, req.project_id)
    budget, budget_check = await lock_budget(session, project, s.amount_excl_gst)
    if not budget_check.ok:
        s.po_hold_reason = None
        return await FIN.hold_for_budget(session, s, ticket, req, project, budget_check)

    # 3. number, amounts and dates
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    item = await session.get(Item, line.item_id) if line.item_id else None
    unit_price, gst_pct = Decimal(values["unit_price"]), Decimal(values["gst_percent"])
    excl, gst, total = amounts(unit_price, line.quantity, gst_pct)
    quote_total = Decimal(values["total"]) if values.get("total") else s.amount_incl_gst
    po_date = india_date(now)
    delivery_days = int(values["delivery_days"])
    deliver_by = po_date + timedelta(days=delivery_days)
    number = await next_number(session, company.get("po_number_format") or F.PO_FORMAT_DEFAULT, po_date)
    reference = f"{number} / {ticket.ticket_number}"
    company_copy = {k: company.get(k) for k in ("legal_name", "gstin", "billing_address")}
    vendor_copy = {"vendor_code": vendor.vendor_code, "name": vendor.name, "address": vendor.address,
                   "gstin": vendor.gstin}
    what = V.line_item(line, item)
    penalty_source = "vendor" if terms.vendor_id else "default"

    # 4. the document, stored by its hash (the same document again is the same file)
    doc = PoDocument(
        po_number=number, po_date=po_date, ticket_number=ticket.ticket_number, company=company_copy,
        delivery_address=req.delivery_location, vendor=vendor_copy,
        lines=[PoLineDoc(description=what["item_name"], item_code=what["item_code"], quantity=line.quantity,
                         unit=what["unit"], unit_price=unit_price, gst_percent=gst_pct, amount_excl_gst=excl,
                         gst_amount=gst, total_incl_gst=total)],
        amount_excl_gst=excl, gst_amount=gst, total_incl_gst=total, payment_terms=values["payment_terms"],
        delivery_days=delivery_days, deliver_by=deliver_by, requested_by=req.need_by,
        penalty_pct_per_day=terms.penalty_pct_per_day, max_penalty_pct=terms.max_penalty_pct,
        grace_days=terms.grace_days, penalty_source=penalty_source, reference=reference)
    pdf = render_po_pdf(doc)
    sha = hashlib.sha256(pdf).hexdigest()
    key = f"po/{ticket.ticket_number}/{sha}.pdf"
    await get_store().put(key, pdf)

    po = PurchaseOrder(
        po_number=number, ticket_id=ticket.id, selection_id=s.id, requisition_id=req.id, project_id=project.id,
        vendor_id=vendor.id, quote_id=s.chosen_quote_id, status="sent", po_date=po_date, amount_excl_gst=excl,
        gst_amount=gst, total_incl_gst=total, quote_total=quote_total, delivery_days=delivery_days,
        deliver_by=deliver_by, requested_by=req.need_by, payment_terms=values["payment_terms"],
        penalty_pct_per_day=terms.penalty_pct_per_day, max_penalty_pct=terms.max_penalty_pct,
        grace_days=terms.grace_days, penalty_source=penalty_source, company=company_copy, vendor=vendor_copy,
        delivery_address=req.delivery_location, pdf_storage_key=key, pdf_sha256=sha, pdf_size_bytes=len(pdf),
        raised_by=by)
    session.add(po)
    await session.flush()
    session.add(PoLine(po_id=po.id, line_no=1, item_id=line.item_id, item_code=what["item_code"],
                       description=what["item_name"], quantity=line.quantity, unit=what["unit"],
                       unit_price=unit_price, gst_percent=gst_pct, amount_excl_gst=excl, gst_amount=gst,
                       total_incl_gst=total))
    committed_before = budget.committed
    budget.committed = committed_before + excl          # section 3: the PO value moves to committed (excl. GST)
    budget.updated_at = now

    # 5. the email to the vendor (agent in CC), PDF attached
    agent = await _agent(identity, ticket)
    subject, body = po_email(doc, vendor)
    message = await MAIL.send(session, kind="po_sent", to=[], vendor=vendor, cc=[agent] if agent else [],
                              subject=subject, body=body, ticket=ticket,
                              attachments=[{"file_name": f"{number.replace('/', '-')}.pdf",
                                            "content_type": "application/pdf", "size_bytes": len(pdf),
                                            "sha256": sha, "storage_key": key, "pages": None}])
    po.email_id = message.id

    # 6. selection, timers, notes, event
    s.status, s.po_hold_reason, s.updated_at = "po_raised", None, now
    hour = hour_length(settings)                         # P2.5 (Q2): 24 h vendor reminder, 48 h agent alert
    session.add_all([Reminder(kind="po_vendor_reminder", ticket_id=ticket.id, po_id=po.id, seq=1,
                              due_at=now + settings.po_date_reminder_hours * hour),
                     Reminder(kind="po_agent_alert", ticket_id=ticket.id, po_id=po.id, seq=1,
                              due_at=now + settings.po_date_agent_hours * hour)])
    stopped = await session.execute(update(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.status == "due",
                                                           Reminder.kind == "quote_validity")
                                    .values(status="cancelled", done_at=now))
    available = budget.amount - budget.spent - budget.committed
    await T.add_note(session, ticket, "work",
                     f"Purchase order {number} raised and emailed to {vendor_text}, finance agent in CC: "
                     f"{CHECK.inr(excl)} excl. GST ({CHECK.inr(total)} incl. GST), deliver by "
                     f"{deliver_by.strftime('%d %b %Y')}. {CHECK.inr(excl)} is committed on project "
                     f"{project.project_code} ({CHECK.inr(available)} still available).",
                     author_id=by, author_type="bot" if by == T.BOT else "person", on_behalf_of=ticket.requester_id)
    if quote_total is not None and abs(total - quote_total) > TOTAL_NOTE_LIMIT:
        await T.add_note(session, ticket, "work",
                         f"The PO total {CHECK.inr(total)} (unit price x quantity + GST) differs from the vendor's "
                         f"quoted total {CHECK.inr(quote_total)} by {CHECK.inr(abs(total - quote_total))}. The PO "
                         "uses the unit price and GST %; please check with the vendor if needed.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    if customer_note:
        await T.add_note(session, ticket, "customer",
                         f"The purchase order for your request {ticket.ticket_number} has been raised; please wait "
                         "for delivery.", author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    publish(session, "p2p.po_raised", ticket_number=ticket.ticket_number, po_number=number, po_id=str(po.id),
            vendor_code=vendor.vendor_code, project_code=project.project_code, amount_excl_gst=str(excl),
            gst_amount=str(gst), total_incl_gst=str(total), quote_total=str(quote_total) if quote_total else None,
            po_date=po_date.isoformat(), deliver_by=deliver_by.isoformat(), requested_by=req.need_by.isoformat(),
            penalty_source=penalty_source, committed_before=str(committed_before),
            committed_after=str(budget.committed), pdf_sha256=sha, message_id=message.message_id, raised_by=by,
            cancelled_timers=stopped.rowcount or 0)
    log.info("po_raised", extra={"ticket": ticket.ticket_number, "po_number": number})
    await session.flush()
    return "po_raised"


def po_email(doc: PoDocument, vendor: Vendor) -> tuple[str, str]:
    """Subject and body. The subject carries the reference "PO... / RT...", so the vendor's reply can be linked
    (P2.5). The full details are in the attached PDF."""
    line = doc.lines[0]
    subject = f"Purchase order {doc.reference}"
    body = "\n".join([
        f"Dear {vendor.contact_person or f'{vendor.name} team'},", "",
        f"Please find attached our purchase order {doc.po_number} for:",
        f"{_qty(line.quantity)} {line.unit} {line.description}"
        + (f" ({line.item_code})" if line.item_code else ""),
        f"Total: {CHECK.inr(doc.total_incl_gst)} including GST ({CHECK.inr(doc.amount_excl_gst)} excluding GST).",
        f"Deliver by: {doc.deliver_by.strftime('%d %b %Y')} ({doc.delivery_days} days after the PO date, as quoted).",
        "", "Please confirm the delivery date by replying to this email, keeping the reference "
            f"\"{doc.reference}\" in the subject.",
        "The delivery address, payment terms and the late-delivery penalty are in the attached purchase order.",
        "We never accept bank details by email.", "",
        f"Regards,\n{doc.company.get('legal_name')}",
    ])
    return subject, body


def _qty(value: Decimal) -> str:
    """2.000 -> '2'."""
    return format(value.normalize(), "f")


# ---------------------------------------------------------------- "Raise PO again" (assigned agent)
async def retry(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, *,
                now: datetime | None = None, settings: Settings | None = None) -> dict:
    from app.supervisor import finalise as FIN

    settings, now = settings or get_settings(), now or _now()
    ticket = await V.get_ticket(session, number)
    rfq: Rfq | None = await latest_rfq(session, ticket, lock=True)
    s = await FIN.get_selection(session, rfq, lock=True) if rfq else None
    ticket = await V.get_ticket(session, number, lock=True)
    FIN._assigned_only(ticket, agent_id)
    if s is not None and s.status == "po_raised":
        po = await get_po(session, ticket)
        return {"action": "unchanged", "ticket_number": ticket.ticket_number, "selection_status": s.status,
                "po_number": po.po_number if po else None}
    if s is None or s.status not in CAN_RAISE:
        raise PurchaseError(409, "po_not_due", f"{ticket.ticket_number} is not waiting for a purchase order.")
    req = await session.get(Requisition, rfq.requisition_id)
    publish(session, "p2p.po_retry", ticket_number=ticket.ticket_number, by=str(agent_id),
            previous_reason=s.po_hold_reason)
    outcome = await raise_po(session, identity, s, ticket, req, now, settings, by=str(agent_id))
    po = await get_po(session, ticket)
    return {"action": outcome, "ticket_number": ticket.ticket_number, "selection_status": s.status,
            "po_hold_reason": s.po_hold_reason, "po_number": po.po_number if po else None}


# ---------------------------------------------------------------- views (finance agents only)
HOLD_LABELS = {"quote_expired": "The chosen quote has expired", "vendor_inactive": "The vendor is inactive",
               "no_quote_email": "The vendor has no quote email",
               "company_details_missing": "Company details are missing",
               "penalty_terms_missing": "Penalty terms are missing",
               "budget_short": "The project budget is short"}


async def _latest_reply(session: AsyncSession, po: PurchaseOrder) -> dict | None:
    from app.models import PoReply
    r = await session.scalar(select(PoReply).where(PoReply.po_id == po.id).order_by(PoReply.created_at.desc())
                             .limit(1))
    if r is None:
        return None
    # P2.5a (owner 28 Nov): the agent stored a date AFTER this reply came -> the agent has read it; the panel shows
    # its flags in grey as "Reviewed: ...". A newer reply is not reviewed until a date is set again.
    reviewed = (po.vendor_delivery_date is not None and po.date_set_by not in (None, T.BOT)
                and po.date_confirmed_at is not None and po.date_confirmed_at >= r.created_at)
    return {"status": r.status, "vendor_date": r.vendor_date.isoformat() if r.vendor_date else None,
            "reason": r.reason, "flags": sorted(k for k, v in (r.flags or {}).items() if v), "reviewed": reviewed,
            "read_at": r.read_at.isoformat() if r.read_at else None, "created_at": r.created_at.isoformat()}


async def _amend_view(session: AsyncSession, po: PurchaseOrder, ticket: Ticket) -> dict:
    """C3: the revision, the versions and whether Amend PO is possible (and why not)."""
    from app.supervisor import po_amend as AMEND
    line = await session.scalar(select(PoLine).where(PoLine.po_id == po.id).order_by(PoLine.line_no))
    ok, why_not = await AMEND.can_amend(session, po, ticket)
    return {"revision": po.revision, "shown_number": f"{po.po_number} Rev {po.revision}" if po.revision
            else po.po_number, "quantity": str(line.quantity) if line else None, "unit": line.unit if line else None,
            "delivery_address": po.delivery_address, "can_amend": ok, "why_not_amend": why_not,
            "versions": await AMEND.versions(session, po)}


async def po_view(session: AsyncSession, ticket: Ticket) -> dict | None:
    """The PO panel: the PO when raised, or why it waits (and whether Raise PO again is possible)."""
    po = await get_po(session, ticket)
    if po is not None:
        money = lambda v: str(v) if v is not None else None   # noqa: E731
        return {"state": "raised", "po_number": po.po_number, "po_date": po.po_date.isoformat(),
                "status": po.status, "vendor_code": po.vendor["vendor_code"], "vendor_name": po.vendor["name"],
                "amount_excl_gst": money(po.amount_excl_gst), "gst_amount": money(po.gst_amount),
                "total_incl_gst": money(po.total_incl_gst), "quote_total": money(po.quote_total),
                "deliver_by": po.deliver_by.isoformat(), "requested_by": po.requested_by.isoformat(),
                "delivery_days": po.delivery_days, "payment_terms": po.payment_terms,
                "penalty": {"pct_per_day": str(po.penalty_pct_per_day), "max_pct": str(po.max_penalty_pct),
                            "grace_days": po.grace_days, "source": po.penalty_source},
                "pdf_sha256": po.pdf_sha256, "pdf_size_bytes": po.pdf_size_bytes, "created_at": po.created_at.isoformat(),
                "can_retry": False, "hold_reason": None, "hold_label": None,
                # P2.5: the vendor's delivery date and the latest reply
                "delivery_date_status": po.delivery_date_status,
                "vendor_delivery_date": po.vendor_delivery_date.isoformat() if po.vendor_delivery_date else None,
                "date_set_by": po.date_set_by,
                "latest_reply": await _latest_reply(session, po),
                "can_set_date": ticket.status not in T.CLOSED,
                **await _amend_view(session, po, ticket)}
    rfq = await latest_rfq(session, ticket)
    s = await session.scalar(select(Selection).where(Selection.rfq_id == rfq.id)) if rfq else None
    if s is None or s.status not in CAN_RAISE:
        return None
    return {"state": "on_hold" if s.status == "po_on_hold" else "waiting", "po_number": None,
            "hold_reason": s.po_hold_reason, "hold_label": HOLD_LABELS.get(s.po_hold_reason or ""),
            "can_retry": ticket.status not in T.CLOSED}
