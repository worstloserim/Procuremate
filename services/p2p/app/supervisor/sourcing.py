"""Supervisor for items that are NOT in the catalogue (docs/P2P_DESIGN.md section 4 "When the item is not in the
catalogue"; Batch P1.7, owner decisions 25 and 26 Nov). Plain rules, no AI.

  start_sourcing()        the requester's item name, specification, quantity, wanted date, address (no estimate)
  raise_sourcing_ticket() called by purchase.confirm(): RT in awaiting_procurement, finance agent by load, email to
                          procurement, the first daily check
  procurement actions     wait (pauses reminders), not_available (closes, reason to the requester), vendor_found
                          (vendor from master data, price, lead time -> cost to the requester); every procurement
                          note counts as an update (procurement_noted)
  requester actions       confirm_cost (budget check, then P1.6 send_approval with amount_basis="final_quote"),
                          cancel (procurement gets a work note and an email; all open reminders cancelled)
  run_one()               the P2P worker: daily check (reminder while no update came, finance agent after 3 days
                          without an update, wait-until pauses), and the requester's 3 days to confirm the cost

Lock order: sourcing row -> reminder rows -> ticket row (approval.py: approval -> reminder -> ticket).
Nothing here commits; routes use commit_or_keep() and the worker commits once per reminder.
Audit events never hold an address or an email; the item name is masked (fields.mask_text), the specification is
only counted.
"""
import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.masterdata import service as S
from app.models import Project, QuoteField, Reminder, Requisition, RequisitionLine, Sourcing, Task, Ticket, Vendor
from app.settings import Settings, get_settings
from app.supervisor import approval as APPROVAL
from app.supervisor import purchase as P
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.sourcing")

KINDS = ("sourcing_check", "confirm_reminder", "confirm_expiry")
OPEN, FOUND = "open", "vendor_found"
QUOTE_REQUESTED = "quote_requested"     # P2.5: the vendor procurement found is asked for a formal quote
MAX_WAIT_DAYS = 90
MAX_LEAD_DAYS = 365
CENT = Decimal("0.01")
NOT_SOURCED = "Your request {ticket} could not be sourced by procurement. Reason: {reason} The ticket is closed."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _qty(d: Decimal) -> str:
    return format(d.normalize(), "f")


def _clean(spec: dict, raw: dict) -> dict:
    try:
        return F.clean(spec, raw)
    except F.Invalid as error:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.",
                            details={"errors": [{"field": e.field, "message": e.message} for e in error.errors]}
                            ) from None


# ---------------------------------------------------------------- who gets procurement emails
async def procurement_recipients(session: AsyncSession, identity: IdentityClient) -> list[dict]:
    """The ONE place that decides who gets procurement emails (owner decision Q6, 26 Nov): every active
    procurement user from Identity. Later: the procurement team mailbox from Data admin > Mailbox (CLAUDE.md open
    item); only this function changes then. Identity down -> IdentityUnavailable (fail closed)."""
    return [{"user_id": p["id"], "email": p["email"]} for p in await identity.procurement_users()]


async def _email_procurement(session: AsyncSession, identity: IdentityClient, ticket: Ticket, *, kind: str,
                             subject: str, body: str) -> None:
    people = await procurement_recipients(session, identity)
    if not people:      # nobody has the procurement role: the work notes still show it on the ticket
        log.warning("procurement_email_no_recipients", extra={"ticket": ticket.ticket_number, "kind": kind})
        return
    await MAIL.send(session, kind=kind, to=people, subject=subject, body=body, ticket=ticket)


# ---------------------------------------------------------------- stage 1 (not in the catalogue)
SOURCING_REQUEST = {
    "request_id": F.Field(F.text(100), required=True),
    "item_name": F.Field(F.text(200), required=True),
    "specification": F.Field(F.text(2000)),
    "quantity": F.Field(P.quantity, required=True),
    "need_by": F.Field(P.need_by, required=True),
    "delivery_location": F.Field(F.text(300)),
}


def draft_text(item_name: str, spec: str | None, qty: Decimal, wanted: date) -> str:
    """No estimate, no lead-time verdict, no promised date (owner decision, 25 Nov)."""
    what = f"{_qty(qty)} {V.NON_CATALOGUE_UNIT} {item_name}" + (f" ({spec})" if spec else "")
    return (f"Noted: {what}. Your wanted date {wanted.isoformat()} is noted for procurement; no delivery date can be "
            "promised before they find a vendor. Please give the project code and task code: the cost is charged to "
            "that project, and the partner who owns it approves it once procurement has found the cost.")


async def start_sourcing(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID,
                         raw: dict) -> tuple[dict, bool]:
    """A draft request for an item that is not in the catalogue. The same request_id again returns it (rule 12)."""
    values = _clean(SOURCING_REQUEST, raw)
    if not values["item_name"]:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "item_name", "message": "is required"}]})
    existing = await session.scalar(select(Requisition).where(Requisition.request_id == values["request_id"]))
    if existing is not None:
        if existing.requester_id != requester_id or existing.source != "non_catalogue":
            raise PurchaseError(409, "conflict", "This request id is already used.")
        line, _ = await P._line_item(session, existing)
        return {**await P.request_view(session, existing),
                "text": draft_text(line.item_name, line.specification, line.quantity, existing.need_by)}, False

    person = await P._requester(session, identity, requester_id)   # no reporting partner -> refused, as today
    location = values["delivery_location"] or await P._default_location(session)
    if not location:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "delivery_location", "message": "is required (no default delivery address is set)"}]})
    spec = values["specification"] or None
    req = Requisition(request_id=values["request_id"], requester_id=requester_id, manager_id=P._manager_id(person),
                      need_by=values["need_by"], delivery_location=location, status="draft", no_vendor=True,
                      source="non_catalogue", estimate_basis={"rule": "non_catalogue", "gst": "excluded"})
    session.add(req)
    await session.flush()
    session.add(RequisitionLine(requisition_id=req.id, line_no=1, item_id=None, item_name=values["item_name"],
                                specification=spec, quantity=values["quantity"]))
    await session.flush()
    publish(session, "p2p.sourcing_requested", requisition_id=str(req.id), requester_id=str(requester_id),
            item_name=F.mask_text(values["item_name"]), specification_chars=len(spec or ""),
            quantity=_qty(values["quantity"]), need_by=values["need_by"].isoformat())
    log.info("sourcing_requested", extra={"has_specification": bool(spec)})
    return {**await P.request_view(session, req),
            "text": draft_text(values["item_name"], spec, values["quantity"], values["need_by"])}, True


# ---------------------------------------------------------------- stage 4 (raise the RT for procurement)
async def _schedule(session: AsyncSession, s: Sourcing, kind: str, due_at: datetime) -> Reminder:
    seq = (await session.scalar(select(func.count(Reminder.id)).where(Reminder.sourcing_id == s.id,
                                                                        Reminder.kind == kind)) or 0) + 1
    reminder = Reminder(kind=kind, ticket_id=s.ticket_id, sourcing_id=s.id, seq=seq, due_at=due_at)
    session.add(reminder)
    await session.flush()
    return reminder


async def _cancel_sourcing_reminders(session: AsyncSession, s: Sourcing, now: datetime, *kinds: str) -> None:
    rows = (await session.scalars(select(Reminder).where(Reminder.sourcing_id == s.id, Reminder.status == "due",
                                                         Reminder.kind.in_(kinds or KINDS)))).all()
    for r in rows:
        r.status, r.done_at = "cancelled", now


async def raise_sourcing_ticket(session: AsyncSession, identity: IdentityClient, req: Requisition, person: dict,
                                project: Project, task: Task, now: datetime | None = None,
                                settings: Settings | None = None) -> Ticket:
    """Stage 4 for an item that is not in the catalogue (owner decision, 25 Nov): an RT (no new prefix, no PT
    ticket) in awaiting_procurement, assigned to a finance agent by load as today; procurement works it."""
    settings, now = settings or get_settings(), now or _now()
    line, _ = await P._line_item(session, req)
    rt = await T.raise_ticket(session, ticket_type="rt", requisition=req)
    await T.set_status(session, rt, "awaiting_procurement", by=T.BOT, by_type="bot",
                       reason="requester confirmed; item not in the catalogue", on_behalf_of=req.requester_id)
    spec = line.specification or "none given"
    what = f"{_qty(line.quantity)} {V.NON_CATALOGUE_UNIT} {line.item_name}"
    await T.add_note(session, rt, "work",
                     f"Item not in the catalogue: {what}. Specification: {spec}. Wanted by {req.need_by.isoformat()} "
                     f"(noted, not promised). Deliver to {req.delivery_location}. Project {project.project_code} / "
                     f"task {task.task_code}. Procurement: please check whether it can be sourced, then add updates, "
                     "a wait-until date, Not available, or Vendor found.",
                     author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    await T.add_note(session, rt, "customer",
                     f"Your request {rt.ticket_number} for {what} is raised. Procurement checks whether this item "
                     "can be sourced; you will be told the result and the cost before anything goes for approval.",
                     author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    await T.assign_by_load(session, identity, rt, project_code=project.project_code)

    s = Sourcing(ticket_id=rt.id, requisition_id=req.id, status=OPEN, last_update_at=now, last_check_at=now,
                 created_at=now)
    session.add(s)
    await session.flush()
    await _schedule(session, s, "sourcing_check", now + settings.sourcing_reminder_every_days *
                    APPROVAL.day_length(settings))
    await _email_procurement(
        session, identity, rt, kind="sourcing_request",
        subject=f"Sourcing needed: {rt.ticket_number} - {what}",
        body="\n".join([f"A requester needs an item that is not in the catalogue.", "",
                        f"Ticket: {rt.ticket_number}", f"Item: {what}", f"Specification: {spec}",
                        f"Wanted by: {req.need_by.isoformat()} (noted, not promised)",
                        f"Project / task: {project.project_code} / {task.task_code}", "",
                        "Please open FinanceFlow > P2P tickets > Sourcing and add an update, a wait-until date, "
                        "Not available (with a reason) or Vendor found (vendor, unit price, lead time)."]))

    req.status, req.manager_id, req.updated_at = "submitted", P._manager_id(person), now
    publish(session, "p2p.request_submitted", requisition_id=str(req.id), requester_id=str(req.requester_id),
            item_code=None, source="non_catalogue", quantity=_qty(line.quantity), estimate_total=None,
            no_vendor=True, project_code=project.project_code, task_code=task.task_code,
            partner_id=str(project.partner_user_id), self_approval=req.self_approval,
            ticket_number=rt.ticket_number, procurement_ticket_number=None)
    log.info("sourcing_ticket_raised", extra={"ticket": rt.ticket_number})
    await session.flush()
    return rt


# ---------------------------------------------------------------- loading
async def _load(session: AsyncSession, number: str) -> tuple[Sourcing, Ticket, Requisition, RequisitionLine]:
    """The sourcing row and its ticket, both locked (sourcing first). 404 when the ticket has no sourcing."""
    ticket = await V.get_ticket(session, number)
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id)
                             .with_for_update().execution_options(populate_existing=True))
    if s is None:
        raise PurchaseError(404, "not_sourcing", f"Ticket {ticket.ticket_number} is not a sourcing request.")
    ticket = await V.get_ticket(session, number, lock=True)
    req = await session.get(Requisition, s.requisition_id)
    line, _ = await P._line_item(session, req)
    return s, ticket, req, line


def _must_be_open(s: Sourcing, ticket: Ticket) -> None:
    if s.status != OPEN or ticket.status in T.CLOSED:
        raise PurchaseError(409, "sourcing_not_open",
                            f"Ticket {ticket.ticket_number} is no longer waiting for procurement ({s.status}).")


def _what(line: RequisitionLine) -> str:
    return f"{_qty(line.quantity)} {V.NON_CATALOGUE_UNIT} {line.item_name}"


# ---------------------------------------------------------------- procurement: updates
async def procurement_noted(session: AsyncSession, ticket: Ticket, now: datetime | None = None) -> bool:
    """A procurement note on a sourcing RT is an update: the daily reminder is skipped and the 3-day counter for
    the finance agent starts again. Returns False when the ticket has no open sourcing."""
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id, Sourcing.status == OPEN))
    if s is None:
        return False
    s.last_update_at = now or _now()
    return True


WAIT = {"days": F.Field(F.whole(MAX_WAIT_DAYS)), "until": F.Field(F.text(10)), "note": F.Field(F.text(500))}


async def wait(session: AsyncSession, actor: uuid.UUID, number: str, raw: dict, *, now: datetime | None = None,
               settings: Settings | None = None) -> dict:
    """"Wait 1 week": reminders pause until that time (days are scaled by TIME_SCALE, a date is not)."""
    settings, now = settings or get_settings(), now or _now()
    values = _clean(WAIT, raw)
    if bool(values["days"]) == bool(values["until"]):
        raise PurchaseError(422, "invalid_fields", "Give either days or a date (until).", details={"errors": [
            {"field": "days", "message": "give either days (1 or more) or until"}]})
    if values["days"]:
        until = now + values["days"] * APPROVAL.day_length(settings)
    else:
        try:
            day = date.fromisoformat(values["until"])
        except ValueError:
            raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
                {"field": "until", "message": "must be a date such as 2026-12-31"}]}) from None
        if day <= now.date() or day > now.date() + timedelta(days=MAX_WAIT_DAYS):
            raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
                {"field": "until", "message": f"must be after today and within {MAX_WAIT_DAYS} days"}]})
        until = datetime.combine(day, time(0), tzinfo=timezone.utc)

    s, ticket, req, line = await _load(session, number)
    _must_be_open(s, ticket)
    s.wait_until, s.last_update_at, s.last_check_at = until, now, now
    await _cancel_sourcing_reminders(session, s, now, "sourcing_check")
    await _schedule(session, s, "sourcing_check", until)
    shown = until.date().isoformat()
    await T.add_note(session, ticket, "work", f"Procurement: wait until {shown}." +
                     (f" {values['note']}" if values["note"] else ""), author_id=str(actor), author_type="person")
    await T.add_note(session, ticket, "customer",
                     f"Procurement expects to share the details for {ticket.ticket_number} by {shown}; the cost will "
                     "be shared with you before anything goes for approval.",
                     author_id=str(actor), author_type="person")
    publish(session, "p2p.sourcing_wait_set", ticket_number=ticket.ticket_number, wait_until=until.isoformat(),
            by=str(actor))
    log.info("sourcing_wait_set", extra={"ticket": ticket.ticket_number})
    return await _answer(session, ticket, "wait_set")


async def not_available(session: AsyncSession, actor: uuid.UUID, number: str, reason: str | None, *,
                        now: datetime | None = None) -> dict:
    now = now or _now()
    reason = " ".join((reason or "").split())
    if not reason:
        raise PurchaseError(422, "reason_required", "Please give a reason; it is shared with the requester.")
    if len(reason) > 500:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "reason", "message": "at most 500 characters"}]})
    s, ticket, req, line = await _load(session, number)
    _must_be_open(s, ticket)
    s.status, s.reason, s.closed_at, s.last_update_at = "not_available", reason, now, now
    await APPROVAL.cancel_ticket_reminders(session, ticket, now)
    trace = await record_trace(
        session, kind="sourcing_result", trigger="procurement",
        context={"ticket": ticket.ticket_number, "quantity": _qty(line.quantity)},
        proposal={"ask": "source_item"}, resolution={"result": "not_available", "reason": F.mask_text(reason)},
        decided_by=str(actor), decided_by_type="person", links=[("ticket", ticket.ticket_number)])
    s.trace_id = trace.id
    await T.set_status(session, ticket, "closed", by=str(actor), by_type="person",
                       reason="procurement: item not available")
    await T.add_note(session, ticket, "work", f"Procurement: not available. Reason: {APPROVAL.sentence(reason)}",
                     author_id=str(actor), author_type="person")
    await T.add_note(session, ticket, "customer",
                     NOT_SOURCED.format(ticket=ticket.ticket_number, reason=APPROVAL.sentence(reason)),
                     author_id=str(actor), author_type="person")
    publish(session, "p2p.sourcing_not_available", ticket_number=ticket.ticket_number, by=str(actor),
            reason=F.mask_text(reason), trace_id=str(trace.id))
    log.info("sourcing_not_available", extra={"ticket": ticket.ticket_number})
    return await _answer(session, ticket, "not_available")


VENDOR_FOUND = {
    "vendor_code": F.Field(F.code, required=True),
    "unit_price": F.Field(F.money, required=True),
    "lead_time_days": F.Field(F.whole(MAX_LEAD_DAYS), required=True),
    "item_code": F.Field(F.code),
    "note": F.Field(F.text(500)),
}


async def vendor_found(session: AsyncSession, actor: uuid.UUID, number: str, raw: dict, *,
                       identity: IdentityClient | None = None, now: datetime | None = None,
                       settings: Settings | None = None) -> dict:
    """Owner decision Q1, 26 Nov: an ACTIVE vendor from master data; the catalogue item link is optional; nothing
    is written to vendor_items.
    P2.5 (owner decision Q1, 28 Nov, option A): the vendor is first asked for a formal quote (RFQ to this ONE
    vendor), so GST %, payment terms and validity come through the quote flow. The requester confirms the QUOTED
    cost after the agent finalises it (quote_ready), then the partner approves it, then the PO."""
    settings, now = settings or get_settings(), now or _now()
    identity = identity or IdentityClient()
    values = _clean(VENDOR_FOUND, raw)
    if values["unit_price"] <= 0:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "unit_price", "message": "must be more than 0"}]})
    vendor = await S.find_vendor(session, values["vendor_code"])
    if vendor is None or vendor.status != "active":
        raise PurchaseError(422, "vendor_not_active", f"Vendor {values['vendor_code']} is not an active vendor. "
                                                      "Add it in Data admin > Vendors first.")
    if not vendor.quote_email:
        raise PurchaseError(422, "vendor_no_quote_email", f"Vendor {vendor.vendor_code} has no quote email, so it "
                                                          "cannot be asked for a quote. Add the quote email in "
                                                          "Data admin > Vendors first.")
    item = None
    if values["item_code"]:
        item = await S.find_item(session, values["item_code"])
        if item is None or item.status != "active":
            raise PurchaseError(422, "item_not_active", f"Item {values['item_code']} is not an active catalogue item.")

    s, ticket, req, line = await _load(session, number)
    _must_be_open(s, ticket)
    total = (values["unit_price"] * line.quantity).quantize(CENT, rounding=ROUND_HALF_UP)
    s.status, s.vendor_id, s.item_id = QUOTE_REQUESTED, vendor.id, item.id if item else None
    s.unit_price, s.total, s.lead_time_days = values["unit_price"], total, values["lead_time_days"]
    s.found_by, s.found_at, s.last_update_at = actor, now, now
    await _cancel_sourcing_reminders(session, s, now, "sourcing_check")
    trace = await record_trace(
        session, kind="sourcing_result", trigger="procurement",
        context={"ticket": ticket.ticket_number, "quantity": _qty(line.quantity)},
        proposal={"ask": "source_item"},
        resolution={"result": "vendor_found", "vendor_code": vendor.vendor_code, "unit_price": str(s.unit_price),
                    "total": str(total), "lead_time_days": s.lead_time_days,
                    "item_code": item.item_code if item else None},
        decided_by=str(actor), decided_by_type="person",
        links=[("ticket", ticket.ticket_number), ("vendor", vendor.vendor_code)]
        + ([("item", item.item_code)] if item else []))
    s.trace_id = trace.id
    await T.add_note(session, ticket, "work",
                     f"Procurement: vendor found {vendor.vendor_code} ({vendor.name}), indicated unit price "
                     f"{CHECK.inr(s.unit_price)} excl. GST, total {CHECK.inr(total)}, lead time {s.lead_time_days} "
                     "days." + (f" Catalogue item {item.item_code}." if item else "") +
                     (f" {values['note']}" if values["note"] else "") +
                     " The vendor is asked for a formal quote (RFQ).", author_id=str(actor), author_type="person")
    await T.add_note(session, ticket, "customer",
                     f"Procurement found a vendor for {ticket.ticket_number} ({_what(line)}); we have asked them for "
                     "a formal quote. You will be asked to confirm the cost.",
                     author_id=str(actor), author_type="person")
    publish(session, "p2p.sourcing_vendor_found", ticket_number=ticket.ticket_number, by=str(actor),
            vendor_code=vendor.vendor_code, unit_price=str(s.unit_price), total=str(total),
            lead_time_days=s.lead_time_days, item_code=item.item_code if item else None, trace_id=str(trace.id))
    log.info("sourcing_vendor_found", extra={"ticket": ticket.ticket_number})
    await _ask_for_quote(session, identity, s, ticket, req, vendor, now, settings)
    return await _answer(session, ticket, "vendor_found")


async def _ask_for_quote(session: AsyncSession, identity: IdentityClient, s: Sourcing, ticket: Ticket,
                         req: Requisition, vendor, now: datetime, settings: Settings):
    """An RFQ to the ONE vendor procurement found (purpose sourcing, minimum 1, next round number)."""
    from app.supervisor import rfq as RFQ
    latest = await RFQ.latest_rfq(session, ticket)
    rfq = await RFQ.send_rfqs(session, identity, ticket, req, round_no=(latest.round + 1) if latest else 1,
                              now=now, settings=settings, vendors=[vendor], purpose="sourcing", min_quotes=1)
    publish(session, "p2p.sourcing_quote_requested", ticket_number=ticket.ticket_number,
            vendor_code=vendor.vendor_code, rfq_id=str(rfq.id), round=rfq.round)
    log.info("sourcing_quote_requested", extra={"ticket": ticket.ticket_number})
    return rfq


async def quote_ready(session: AsyncSession, selection, ticket: Ticket, req: Requisition, now: datetime,
                      settings: Settings) -> str:
    """Option A step 4 (owner decision Q1, 28 Nov): the agent finalised the vendor's quote BEFORE any approval.
    The requester gets the quoted cost (excl. GST, the GST, the delivery days) and 3 days to confirm it; the
    selection waits (awaiting_approval) for the requester and then the partner. Budget and owner are checked at
    confirm_cost, the budget again (locked) at the PO."""
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id)
                             .with_for_update().execution_options(populate_existing=True))
    line, _ = await P._line_item(session, req)
    values = {f.field: f.value for f in (await session.scalars(
        select(QuoteField).where(QuoteField.quote_id == selection.chosen_quote_id))).all()}
    wait_days, day = settings.cost_confirm_wait_days, APPROVAL.day_length(settings)
    gst = selection.amount_incl_gst - selection.amount_excl_gst
    s.status, s.vendor_id = FOUND, selection.vendor_id
    s.unit_price, s.total = Decimal(values["unit_price"]), selection.amount_excl_gst
    s.lead_time_days, s.last_update_at = int(values["delivery_days"]), now
    s.confirm_expires_at = now + wait_days * day
    for d in range(1, wait_days):
        await _schedule(session, s, "confirm_reminder", now + d * day)
    await _schedule(session, s, "confirm_expiry", s.confirm_expires_at)
    selection.status, selection.updated_at = "awaiting_approval", now
    await T.set_status(session, ticket, "awaiting_requester_confirmation", by=T.BOT, by_type="bot",
                       reason="the vendor's quote is finalised", on_behalf_of=req.requester_id)
    await T.add_note(session, ticket, "customer",
                     f"The vendor's quote for {ticket.ticket_number} ({_what(line)}) is in: the cost is "
                     f"{CHECK.inr(s.total)} excluding GST ({CHECK.inr(selection.amount_incl_gst)} including "
                     f"{CHECK.inr(gst)} GST), and delivery is {s.lead_time_days} days after the order. Please confirm "
                     "in the chat or on My requests to send it for partner approval, or cancel. Without your "
                     f"confirmation the ticket closes on day {wait_days}.",
                     author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    publish(session, "p2p.sourcing_quote_ready", ticket_number=ticket.ticket_number,
            amount_excl_gst=str(selection.amount_excl_gst), amount_incl_gst=str(selection.amount_incl_gst),
            lead_time_days=s.lead_time_days, confirm_expires_at=s.confirm_expires_at.isoformat())
    log.info("sourcing_quote_ready", extra={"ticket": ticket.ticket_number})
    return "awaiting_approval"


async def back_to_procurement(session: AsyncSession, identity: IdentityClient, rfq, ticket: Ticket, selection,
                              *, declined: list, no_reply: list, now: datetime, settings: Settings) -> None:
    """Owner decision Q14 (28 Nov): the vendor procurement found declined or did not quote -> the sourcing opens
    again for procurement (daily reminders start again). Owner addition: the procurement note and email name the
    vendor and what happened, so procurement does not pick the same vendor again without knowing."""
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id)
                             .with_for_update().execution_options(populate_existing=True))
    req = await session.get(Requisition, s.requisition_id)
    line, _ = await P._line_item(session, req)
    parts = ([f"{v.vendor_code} ({v.name}) declined to quote" for v in declined]
             + [f"{v.vendor_code} ({v.name}) did not send a quote" for v in no_reply])
    happened = "; ".join(parts) or "the vendor gave no usable quote"
    rfq.status, rfq.closed_at = "closed", now
    if selection is not None:
        selection.status, selection.updated_at = "closed", now
    cancelled = await APPROVAL.cancel_ticket_reminders(session, ticket, now)
    s.status, s.last_update_at, s.last_check_at, s.agent_alerted_at = OPEN, now, now, None
    await _schedule(session, s, "sourcing_check", now + settings.sourcing_reminder_every_days *
                    APPROVAL.day_length(settings))
    text = (f"Back to procurement: {happened}. Please find another vendor for {ticket.ticket_number} "
            f"({_what(line)}) and use Vendor found again, or Not available.")
    await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    await T.add_note(session, ticket, "customer",
                     f"The vendor could not give a quote for {ticket.ticket_number}; procurement is looking for "
                     "another vendor. You will be told.", author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    await _email_procurement(session, identity, ticket, kind="sourcing_back_to_procurement",
                             subject=f"Sourcing again: {ticket.ticket_number} - {_what(line)}", body=text)
    publish(session, "p2p.sourcing_back_to_procurement", ticket_number=ticket.ticket_number, rfq_id=str(rfq.id),
            declined_vendor_codes=[v.vendor_code for v in declined],
            no_reply_vendor_codes=[v.vendor_code for v in no_reply], cancelled_timers=cancelled)
    log.info("sourcing_back_to_procurement", extra={"ticket": ticket.ticket_number})


async def request_quote(session: AsyncSession, identity: IdentityClient, ticket: Ticket, req: Requisition, *,
                        now: datetime, settings: Settings | None = None, by: str = T.BOT):
    """Tickets from the old flow (approved on procurement's price before P2.5): an RFQ to the sourcing vendor.
    Then finalise -> budget -> 10% rule against the APPROVED amount -> PO, as for catalogue items."""
    settings = settings or get_settings()
    s = await session.scalar(select(Sourcing).where(Sourcing.ticket_id == ticket.id))
    if s is None or s.vendor_id is None:
        raise PurchaseError(409, "no_sourcing_vendor", f"{ticket.ticket_number} has no vendor from procurement.")
    vendor = await session.get(Vendor, s.vendor_id)
    if vendor.status != "active" or not vendor.quote_email:
        raise PurchaseError(409, "vendor_no_quote_email", f"Vendor {vendor.vendor_code} is inactive or has no quote "
                                                          "email; fix it in Data admin > Vendors first.")
    rfq = await _ask_for_quote(session, identity, s, ticket, req, vendor, now, settings)
    await T.add_note(session, ticket, "work", f"The vendor {vendor.vendor_code} ({vendor.name}) is asked for a "
                                              "formal quote; the PO follows the usual finalise, budget and 10% "
                                              "rules.", author_id=by, author_type="bot" if by == T.BOT else "person",
                     on_behalf_of=ticket.requester_id)
    return rfq


async def _answer(session: AsyncSession, ticket: Ticket, action: str) -> dict:
    await session.flush()
    return {"action": action, **await V.ticket_detail(session, ticket)}


# ---------------------------------------------------------------- requester: confirm the cost or cancel
async def _own(session: AsyncSession, requester_id: uuid.UUID, number: str):
    """The requester's own sourcing ticket; someone else's answers 404 (its existence is not revealed)."""
    try:
        s, ticket, req, line = await _load(session, number)
    except PurchaseError as error:
        if error.status == 404:
            raise PurchaseError(404, "ticket_not_found", f"Ticket {number} does not exist.") from None
        raise
    if ticket.requester_id != requester_id:
        raise PurchaseError(404, "ticket_not_found", f"Ticket {number} does not exist.")
    return s, ticket, req, line


def _my_view(ticket: Ticket, s: Sourcing, text: str, action: str) -> dict:
    return {"action": action, "ticket_number": ticket.ticket_number, "status": ticket.status,
            "sourcing": V.sourcing_view(s), "text": text}


async def confirm_cost(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID, number: str, *,
                       now: datetime | None = None) -> dict:
    """"Send for approval" after "Vendor found". Codes, owner and budget are checked again against the FINAL cost
    (owner decision Q5, 26 Nov); then P1.6 send_approval(amount_basis="final_quote"). Again = unchanged."""
    now = now or _now()
    s, ticket, req, line = await _own(session, requester_id, number)
    if s.status == "confirmed":
        return _my_view(ticket, s, f"{ticket.ticket_number} is already sent for partner approval.", "unchanged")
    if s.status != FOUND or ticket.status != "awaiting_requester_confirmation":
        raise PurchaseError(409, "nothing_to_confirm",
                            f"{ticket.ticket_number} has no cost waiting for your confirmation.")
    await P._requester(session, identity, requester_id)
    project, task = await session.get(Project, req.project_id), await session.get(Task, req.task_id)
    result = await CHECK.check_codes(session, identity, project.project_code, task.task_code)
    if isinstance(result, CHECK.CodeProblem):
        publish(session, "p2p.check_failed", requisition_id=str(req.id), requester_id=str(requester_id),
                check=result.which, reason=result.reason, project_code=project.project_code,
                task_code=task.task_code, ticket_number=ticket.ticket_number)
        raise PurchaseError(422, "wrong_code", result.message + " Please contact finance support.",
                            details={"which": result.which, "reason": result.reason}, keep=True)
    project, owner = result.project, result.owner
    budget = await CHECK.check_budget(session, project, s.total)
    if not budget.ok:          # stage 3 against the final cost; the requester confirms again after funds come
        publish(session, "p2p.request_on_hold_budget", requisition_id=str(req.id), requester_id=str(requester_id),
                project_code=project.project_code, partner_id=str(project.partner_user_id),
                estimate_total=str(s.total), available=str(budget.available), shortfall=str(budget.shortfall),
                ticket_number=ticket.ticket_number, amount_basis="final_quote")
        await T.add_note(session, ticket, "customer",
                         f"Your request {ticket.ticket_number} is on hold: project {project.project_code} does not "
                         "have enough budget for this cost. Confirm again once the partner who owns the project "
                         "has arranged funds.", author_id=T.BOT, author_type="bot", on_behalf_of=requester_id)
        log.info("purchase_refused", extra={"reason": "budget_short"})
        raise PurchaseError(409, "budget_short", P._on_hold_text(project) + " Confirm again once funds are "
                                                                             "arranged.", keep=True)

    req.partner_id, req.self_approval = project.partner_user_id, project.partner_user_id == requester_id
    s.status = "confirmed"
    await _cancel_sourcing_reminders(session, s, now, "confirm_reminder", "confirm_expiry")
    await T.add_note(session, ticket, "customer",
                     f"You confirmed the cost of {CHECK.inr(s.total)} (GST extra) for {ticket.ticket_number}. "
                     + ("As the owner of the project you approve it yourself in your Approvals tab."
                        if req.self_approval else
                        f"It is sent to {owner.get('full_name')}, the partner who owns project "
                        f"{project.project_code}, for approval."),
                     author_id=str(requester_id), author_type="person")
    publish(session, "p2p.sourcing_cost_confirmed", ticket_number=ticket.ticket_number,
            requester_id=str(requester_id), total=str(s.total))
    await APPROVAL.send_approval(session, identity, ticket, req, amount=s.total, amount_basis="final_quote")
    await session.flush()
    text = (f"{ticket.ticket_number} is sent for approval: you own the project, so please approve it in your "
            "Approvals tab (self-approval)." if req.self_approval else
            f"{ticket.ticket_number} is sent to {owner.get('full_name')} for approval.")
    return _my_view(ticket, s, text, "confirmed")


CANCELLABLE = ("awaiting_procurement", "awaiting_requester_confirmation")
OPEN_SELECTION = ("no_usable_quote", "recommended", "awaiting_approval")


async def close_quote_flow(session: AsyncSession, ticket: Ticket, now: datetime, reason: str) -> None:
    """P2.5: the sourcing ticket stops (cancel, cost not confirmed): its RFQ closes (later replies are refused) and
    an open selection closes (p2p.selection_closed)."""
    from app.models import Rfq, Selection
    rfq = await session.scalar(select(Rfq).where(Rfq.ticket_id == ticket.id).order_by(Rfq.round.desc()).limit(1)
                               .with_for_update().execution_options(populate_existing=True))
    if rfq is None:
        return
    if rfq.status == "open":
        rfq.status, rfq.closed_at = "closed", now
    sel = await session.scalar(select(Selection).where(Selection.rfq_id == rfq.id)
                               .with_for_update().execution_options(populate_existing=True))
    if sel is not None and sel.status in OPEN_SELECTION:
        sel.status, sel.updated_at = "closed", now
        publish(session, "p2p.selection_closed", ticket_number=ticket.ticket_number, approval_id=None,
                reason=reason, cancelled_timers=0)


async def cancel(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID, number: str, *,
                 now: datetime | None = None) -> dict:
    """The requester stops the sourcing request before it goes for approval. Procurement gets a work note and an
    email; every open reminder is cancelled (owner addition, 26 Nov). Again = unchanged."""
    now = now or _now()
    s, ticket, req, line = await _own(session, requester_id, number)
    if ticket.status == "cancelled":
        return _my_view(ticket, s, f"{ticket.ticket_number} is already cancelled.", "unchanged")
    if ticket.status not in CANCELLABLE:
        raise PurchaseError(409, "cannot_cancel", f"{ticket.ticket_number} can no longer be cancelled here; please "
                                                  "contact finance support.")
    before = ticket.status
    s.status, s.closed_at = "cancelled", now
    await APPROVAL.cancel_ticket_reminders(session, ticket, now)
    await close_quote_flow(session, ticket, now, "cancelled")
    await T.set_status(session, ticket, "cancelled", by=str(requester_id), by_type="person",
                       reason="cancelled by the requester")
    await T.add_note(session, ticket, "work", "The requester cancelled this request. Procurement: no further "
                                              "sourcing needed.", author_id=str(requester_id), author_type="person")
    await T.add_note(session, ticket, "customer", f"You cancelled your request {ticket.ticket_number}.",
                     author_id=str(requester_id), author_type="person")
    await _email_procurement(session, identity, ticket, kind="sourcing_cancelled",
                             subject=f"Cancelled: {ticket.ticket_number} - {_what(line)}",
                             body=f"The requester cancelled {ticket.ticket_number} ({_what(line)}). No further "
                                  "sourcing is needed.")
    publish(session, "p2p.request_cancelled", ticket_number=ticket.ticket_number, requester_id=str(requester_id),
            status_before=before, by=str(requester_id))
    log.info("sourcing_cancelled", extra={"ticket": ticket.ticket_number})
    return _my_view(ticket, s, f"Okay, {ticket.ticket_number} is cancelled. Procurement has been told.", "cancelled")


# ---------------------------------------------------------------- timers (P2P worker)
async def run_one(session: AsyncSession, reminder_id: int, sourcing_id: uuid.UUID | None, now: datetime,
                  settings: Settings, identity: IdentityClient | None = None) -> int:
    identity = identity or IdentityClient()
    s = None
    if sourcing_id is not None:
        s = await session.scalar(select(Sourcing).where(Sourcing.id == sourcing_id)
                                 .with_for_update().execution_options(populate_existing=True))
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id)
                                  .with_for_update().execution_options(populate_existing=True))
    wanted = OPEN if reminder.kind == "sourcing_check" else FOUND
    if s is None or s.status != wanted or ticket.status in T.CLOSED:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0
    req = await session.get(Requisition, s.requisition_id)
    line, _ = await P._line_item(session, req)
    if reminder.kind == "sourcing_check":
        await _daily_check(session, identity, s, ticket, line, now, settings)
    elif reminder.kind == "confirm_reminder":
        await T.add_note(session, ticket, "customer",
                         f"{ticket.ticket_number}: procurement found a vendor; the cost is {CHECK.inr(s.total)} (GST "
                         "extra). Please confirm it to send it for partner approval, or cancel; otherwise this "
                         f"ticket closes on day {settings.cost_confirm_wait_days}.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.sourcing_confirm_reminder_sent", ticket_number=ticket.ticket_number, day=reminder.seq)
    else:   # confirm_expiry
        days = settings.cost_confirm_wait_days
        s.status, s.closed_at = "expired", now
        await _cancel_sourcing_reminders(session, s, now)
        await close_quote_flow(session, ticket, now, "cost_not_confirmed")
        await T.set_status(session, ticket, "closed", by=T.BOT, by_type="bot",
                           reason=f"cost not confirmed in {days} days", on_behalf_of=ticket.requester_id)
        await T.add_note(session, ticket, "work", f"The requester did not confirm the cost in {days} days; the "
                                                  "ticket is closed.", author_id=T.BOT, author_type="bot")
        await T.add_note(session, ticket, "customer",
                         f"Your request {ticket.ticket_number} is closed because the cost was not confirmed within "
                         f"{days} days. You can raise a new request in the chat.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.sourcing_cost_expired", ticket_number=ticket.ticket_number,
                requester_id=str(ticket.requester_id))
        log.info("sourcing_cost_expired", extra={"ticket": ticket.ticket_number})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


async def _daily_check(session: AsyncSession, identity: IdentityClient, s: Sourcing, ticket: Ticket,
                       line: RequisitionLine, now: datetime, settings: Settings) -> None:
    """Owner decision, 25 Nov: a reminder email to procurement while no update came since the last check; a
    wait-until date pauses it; after 3 days without an update the RT's finance agent is brought in (once)."""
    day = APPROVAL.day_length(settings)
    if s.wait_until and s.wait_until > now:          # paused: check again when the wait ends
        await _schedule(session, s, "sourcing_check", s.wait_until)
        return
    if s.last_update_at <= s.last_check_at:          # no update since the last check
        passed = s.wait_until is not None
        await _email_procurement(
            session, identity, ticket, kind="sourcing_reminder",
            subject=f"Reminder: sourcing {ticket.ticket_number} - {_what(line)}",
            body=(f"The promised date for {ticket.ticket_number} ({_what(line)}) has passed. Please share the vendor "
                  "details, a new date, or Not available." if passed else
                  f"Vendor details are still needed for {ticket.ticket_number} ({_what(line)}). When can you share "
                  "them? Please add an update, a wait-until date, Not available or Vendor found."))
        publish(session, "p2p.sourcing_reminder_sent", ticket_number=ticket.ticket_number, after_wait=passed)
        log.info("sourcing_reminder_sent", extra={"ticket": ticket.ticket_number})
    quiet_since = max(s.last_update_at, s.wait_until or s.last_update_at)
    if s.agent_alerted_at is None and now - quiet_since >= settings.sourcing_agent_after_days * day:
        await _alert_agent(session, identity, s, ticket, line, now, settings)
    s.last_check_at = now
    await _schedule(session, s, "sourcing_check", now + settings.sourcing_reminder_every_days * day)


async def _alert_agent(session: AsyncSession, identity: IdentityClient, s: Sourcing, ticket: Ticket,
                       line: RequisitionLine, now: datetime, settings: Settings) -> None:
    days = settings.sourcing_agent_after_days
    s.agent_alerted_at = now
    await T.add_note(session, ticket, "work",
                     f"Procurement has not given an update in {days} days. Finance support: please help get the "
                     "vendor details.", author_id=T.BOT, author_type="bot")
    agent = await identity.hierarchy(ticket.assigned_agent_id) if ticket.assigned_agent_id else None
    if agent and agent.get("email"):
        await MAIL.send(session, kind="sourcing_agent_alert", to=[{"user_id": agent["user_id"],
                                                                    "email": agent["email"]}],
                        subject=f"Please help: {ticket.ticket_number} has no procurement update in {days} days",
                        body=f"Procurement has not updated {ticket.ticket_number} ({_what(line)}) in {days} days. "
                             "Please help get the vendor details.", ticket=ticket)
    publish(session, "p2p.sourcing_agent_alerted", ticket_number=ticket.ticket_number,
            agent_id=str(ticket.assigned_agent_id) if ticket.assigned_agent_id else None, days=days)
    log.info("sourcing_agent_alerted", extra={"ticket": ticket.ticket_number})
