"""Supervisor, stages 1 to 4 of a purchase (docs/P2P_DESIGN.md sections 4, 5, 10, 13). Plain rules, no AI.

The Chat service's Request agent calls these three steps, one chat message each:
  start_request()  stage 1: item, quantity, need-by date, delivery location -> estimate (or "no vendor")
  check_codes()    stages 2 and 3: project and task code, approving partner (= project OWNER), budget
  confirm()        stage 4: raise the RT ticket (+ PT procurement ticket when no vendor exists), notes,
                   assignment by load; then stage 5 starts (app/supervisor/approval.py, P1.6)
Every step re-checks the requester in Identity: a requester with no reporting partner who is not a partner is
refused (CLAUDE.md open item; the hierarchy is still needed for the manager in CC). Identity down = 503,
nothing saved (fail closed).

Nothing here commits: the route calls commit_or_keep(), so a change, its outbox event and its decision trace
are saved together (rule 10). A refusal that must be audited (p2p.check_failed ...) is raised with keep=True.
"""
import logging
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.masterdata import service as S
from app.masterdata import settings_data as C
from app.models import Item, Project, Requisition, RequisitionLine, Task, Ticket, TraceLink
from app.supervisor import approval as APPROVAL
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.purchase")

MAX_QUANTITY = Decimal("1000000")
QTY_STEP = Decimal("0.001")
NO_REPORTING_PARTNER = "No reporting partner is set for you; please ask the data admin."


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- field checks
def quantity(value) -> Decimal:
    try:
        d = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError("must be a number such as 2") from None
    if not d.is_finite() or d <= 0:
        raise ValueError("must be more than 0")
    if d != d.quantize(QTY_STEP):
        raise ValueError("at most 3 decimals")
    if d > MAX_QUANTITY:
        raise ValueError(f"must be at most {MAX_QUANTITY}")
    return d


def need_by(value) -> date:
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError("must be a date such as 2026-12-31") from None
    if d < date.today():
        raise ValueError("must be today or later")
    return d


REQUEST = {
    "request_id": F.Field(F.text(100), required=True),
    "item_code": F.Field(F.code, required=True),
    "quantity": F.Field(quantity, required=True),
    "need_by": F.Field(need_by, required=True),
    "delivery_location": F.Field(F.text(300)),
}


def _clean(spec: dict, raw: dict) -> dict:
    try:
        return F.clean(spec, raw)
    except F.Invalid as error:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.",
                            details={"errors": [{"field": e.field, "message": e.message} for e in error.errors]}
                            ) from None


def _qty(d: Decimal) -> str:
    """2.000 -> 2, 1.500 -> 1.5"""
    return format(d.normalize(), "f")


def _s(value: Decimal | None) -> str | None:
    """Money for JSON (events, traces): '80000.00', or None."""
    return None if value is None else str(value)


# ---------------------------------------------------------------- requester (Identity, fail closed)
async def _requester(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID) -> dict:
    person = await identity.hierarchy(requester_id)   # IdentityUnavailable -> 503, nothing saved
    if person is None or not person.get("is_active"):
        raise PurchaseError(403, "requester_not_active", "Your account is not active. Please contact the data admin.")
    if not person.get("reporting_partner") and not person.get("is_partner"):
        publish(session, "p2p.request_refused", requester_id=str(requester_id), reason="no_reporting_partner")
        log.info("purchase_refused", extra={"reason": "no_reporting_partner"})
        raise PurchaseError(422, "no_reporting_partner", NO_REPORTING_PARTNER, keep=True)
    return person


def _manager_id(person: dict) -> uuid.UUID | None:
    manager = person.get("reporting_manager")
    return uuid.UUID(manager["id"]) if manager else None


async def _default_location(session: AsyncSession) -> str | None:
    """Section 3: the first delivery address of the company is the default."""
    company = await C.get_value(session, C.COMPANY)
    addresses = (company or {}).get("delivery_addresses") or []
    return f"{addresses[0]['label']}: {addresses[0]['address']}" if addresses else None


# ---------------------------------------------------------------- loading
async def _own(session: AsyncSession, requester_id: uuid.UUID, requisition_id: uuid.UUID) -> Requisition:
    """The requester's own request, locked until commit (two confirms at once cannot both raise a ticket).
    Someone else's request answers 404, so its existence is not revealed."""
    req = await session.scalar(select(Requisition).where(Requisition.id == requisition_id)
                               .with_for_update().execution_options(populate_existing=True))
    if req is None or req.requester_id != requester_id:
        raise PurchaseError(404, "request_not_found", "This purchase request does not exist.")
    return req


async def _line_item(session: AsyncSession, req: Requisition) -> tuple[RequisitionLine, Item | None]:
    """The first line and its catalogue item (None for an item that is not in the catalogue, P1.7)."""
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    return line, (await session.get(Item, line.item_id) if line.item_id else None)


async def request_view(session: AsyncSession, req: Requisition) -> dict:
    line, item = await _line_item(session, req)
    project = await session.get(Project, req.project_id) if req.project_id else None
    task = await session.get(Task, req.task_id) if req.task_id else None
    estimate = None
    if not req.no_vendor:
        estimate = {"total": str(req.estimate_total), "low": str(req.estimate_low), "currency": "INR",
                    "gst": "excluded", "vendors": len(req.estimate_basis.get("vendors", [])),
                    "lead_time_days": req.estimate_basis.get("lead_time_days")}
    what = V.line_item(line, item)
    return {"requisition_id": str(req.id), "status": req.status, "source": req.source,
            "item": {"item_code": what["item_code"], "name": what["item_name"], "unit": what["unit"],
                     "item_type": item.item_type if item else None, "specification": what["specification"]},
            "quantity": _qty(line.quantity), "need_by": req.need_by.isoformat(),
            "delivery_location": req.delivery_location, "no_vendor": req.no_vendor, "estimate": estimate,
            "project_code": project.project_code if project else None,
            "task_code": task.task_code if task else None, "self_approval": req.self_approval}


# ---------------------------------------------------------------- texts (shown in chat; prices exclude GST)
def estimate_text(item: Item, qty: Decimal, req: Requisition) -> str:
    """Built from the SAVED request, so a retry shows the same text even if a price changed since."""
    ask = (" Please give the project code and task code: the amount is charged to that project and needs the "
           "approval of the partner who owns it.")
    if req.no_vendor:
        return (f"No vendor is on record for {item.name}, so the cost cannot be estimated yet. If you go ahead, "
                "procurement will find vendors and the cost will be shared for partner approval." + ask)
    text = f"Estimated cost for {_qty(qty)} {item.unit} of {item.name}: about {CHECK.inr(req.estimate_total)}"
    if req.estimate_low != req.estimate_total:
        text += f" (vendor prices give {CHECK.inr(req.estimate_low)} to {CHECK.inr(req.estimate_total)})"
    text += ". Prices exclude GST."
    lead = req.estimate_basis.get("lead_time_days")
    if lead:
        days = f"{lead['min']}" if lead["min"] == lead["max"] else f"{lead['min']} to {lead['max']}"
        text += f" Usual delivery time: {days} days."
    return text + ask


# ---------------------------------------------------------------- stage 1: request and estimate
async def start_request(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID,
                        raw: dict) -> tuple[dict, bool]:
    """Returns (answer, created). The same request_id again returns the same request (rule 12)."""
    values = _clean(REQUEST, raw)
    existing = await session.scalar(select(Requisition).where(Requisition.request_id == values["request_id"]))
    if existing is not None:
        if existing.requester_id != requester_id:
            raise PurchaseError(409, "conflict", "This request id is already used.")
        line, item = await _line_item(session, existing)
        return {**await request_view(session, existing), "text": estimate_text(item, line.quantity, existing)}, False

    person = await _requester(session, identity, requester_id)
    item = await S.find_item(session, values["item_code"])
    if item is None:
        raise PurchaseError(404, "item_not_found", f"Item {values['item_code']} is not in the catalogue.")
    if item.status != "active":
        raise PurchaseError(422, "item_inactive", f"Item {item.item_code} is no longer available in the catalogue.")
    location = values["delivery_location"] or await _default_location(session)
    if not location:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "delivery_location", "message": "is required (no default delivery address is set)"}]})

    qty = values["quantity"]
    est = await CHECK.estimate(session, item, qty)
    basis = {"rule": "highest_latest_price", "gst": "excluded", "item_code": item.item_code,
             "quantity": _qty(qty), "lead_time_days": None if est.lead_max is None else
             {"min": est.lead_min, "max": est.lead_max},
             "vendors": [{**v, "price": str(v["price"])} for v in est.vendors]}
    trace = await record_trace(
        session, kind="estimate_shown", trigger="purchase_request",
        context={"item_code": item.item_code, "quantity": _qty(qty), "vendor_prices": basis["vendors"]},
        proposal={"estimate_total": _s(est.total), "low": _s(est.low), "no_vendor": est.no_vendor},
        resolution={"shown": True, "rule": basis["rule"], "gst": "excluded"},
        decided_by=T.BOT, decided_by_type="bot",
        links=[("item", item.item_code)] + [("vendor", v["vendor_code"]) for v in est.vendors])
    req = Requisition(request_id=values["request_id"], requester_id=requester_id, manager_id=_manager_id(person),
                      need_by=values["need_by"], delivery_location=location, status="draft",
                      no_vendor=est.no_vendor, estimate_total=est.total, estimate_low=est.low,
                      estimate_basis=basis, estimate_trace_id=trace.id)
    session.add(req)
    await session.flush()
    session.add(RequisitionLine(requisition_id=req.id, line_no=1, item_id=item.id, quantity=qty,
                                unit_price=est.unit_high,
                                line_total=est.total))
    await session.flush()
    publish(session, "p2p.estimate_shown", requisition_id=str(req.id), requester_id=str(requester_id),
            item_code=item.item_code, quantity=_qty(qty), estimate_total=_s(est.total),
            estimate_low=_s(est.low), no_vendor=est.no_vendor, vendors=len(est.vendors),
            trace_id=str(trace.id))
    log.info("estimate_shown", extra={"no_vendor": est.no_vendor, "vendors": len(est.vendors)})
    return {**await request_view(session, req), "text": estimate_text(item, qty, req)}, True


# ---------------------------------------------------------------- stages 2 and 3: codes and budget
async def _code_failed(session: AsyncSession, req: Requisition, problem: CHECK.CodeProblem, project_code: str,
                       task_code: str) -> PurchaseError:
    """Back to draft (confirm needs good codes), audit event p2p.check_failed, refusal kept (committed)."""
    req.status, req.project_id, req.task_id, req.partner_id, req.self_approval = "draft", None, None, None, False
    req.updated_at = _now()
    publish(session, "p2p.check_failed", requisition_id=str(req.id), requester_id=str(req.requester_id),
            check=problem.which, reason=problem.reason, project_code=project_code, task_code=task_code)
    log.info("purchase_refused", extra={"reason": f"{problem.which}_{problem.reason}"})
    return PurchaseError(422, "wrong_code", problem.message,
                         details={"which": problem.which, "reason": problem.reason}, keep=True)


async def _budget_short(session: AsyncSession, req: Requisition, project: Project,
                        result: CHECK.BudgetResult) -> None:
    """Stage 3: the request goes on hold. The event carries the shortfall for the partner email and the
    finance support notice (sent by the mail batch). The requester is not shown budget figures."""
    req.status, req.updated_at = "on_hold_budget", _now()
    publish(session, "p2p.request_on_hold_budget", requisition_id=str(req.id), requester_id=str(req.requester_id),
            project_code=project.project_code, partner_id=str(project.partner_user_id),
            estimate_total=str(req.estimate_total), available=str(result.available),
            shortfall=str(result.shortfall))
    log.info("purchase_refused", extra={"reason": "budget_short"})


def _on_hold_text(project: Project) -> str:
    return (f"Project {project.project_code} does not have enough budget for this request, so the request is on "
            "hold until the partner who owns the project arranges funds.")


async def check_request_codes(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID,
                              requisition_id: uuid.UUID, raw: dict) -> dict:
    req = await _own(session, requester_id, requisition_id)
    if req.status == "submitted":
        raise PurchaseError(409, "already_submitted", "This request is already raised as a ticket.")
    await _requester(session, identity, requester_id)
    project_code, task_code = str(raw.get("project_code") or ""), str(raw.get("task_code") or "")
    result = await CHECK.check_codes(session, identity, project_code, task_code)
    if isinstance(result, CHECK.CodeProblem):
        raise await _code_failed(session, req, result, project_code.strip().upper(), task_code.strip().upper())

    project, task, owner = result.project, result.task, result.owner
    req.project_id, req.task_id, req.partner_id = project.id, task.id, project.partner_user_id
    req.self_approval = project.partner_user_id == requester_id
    req.updated_at = _now()
    budget = None if req.no_vendor else await CHECK.check_budget(session, project, req.estimate_total)
    publish(session, "p2p.request_checked", requisition_id=str(req.id), requester_id=str(requester_id),
            project_code=project.project_code, task_code=task.task_code, partner_id=str(project.partner_user_id),
            self_approval=req.self_approval, budget_ok=None if budget is None else budget.ok)

    if budget is not None and not budget.ok:
        await _budget_short(session, req, project, budget)
        text = _on_hold_text(project)
    else:
        req.status = "codes_ok"
        if req.self_approval:
            text = (f"Project {project.project_code} / task {task.task_code} is valid. You own this project, so you "
                    "approve this request yourself; it is marked as a self-approval in the audit trail.")
        else:
            text = (f"Project {project.project_code} / task {task.task_code} is valid. The cost is charged to this "
                    f"project and needs approval from {owner.get('full_name')}, the partner who owns it.")
        if req.source == "non_catalogue":   # P1.7: no cost yet; the partner approves once procurement has it
            text += (" Shall I send the request to procurement? They check whether the item can be sourced; "
                     "the cost goes for approval once it is known.")
        else:
            text += (" Shall I raise the ticket so procurement can find vendors?" if req.no_vendor
                     else " Shall I send the approval request?")
    await session.flush()
    return {**await request_view(session, req),
            "approver": {"user_id": str(project.partner_user_id), "full_name": owner.get("full_name"),
                         "email": owner.get("email")},
            "budget_ok": None if budget is None else budget.ok, "text": text}


# ---------------------------------------------------------------- stage 1: change the delivery address
DELIVERY = {"delivery_location": F.Field(F.text(300), required=True)}
CHANGEABLE = ("draft", "codes_ok", "on_hold_budget")


async def change_delivery(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID,
                          requisition_id: uuid.UUID, raw: dict) -> dict:
    """The requester changes the delivery address until the RT ticket is raised (P1.5 fix, section 4 stage 1).
    Same field rule as stage 1. The audit event names the field, never the address (it can be a home address);
    the address is never logged either. Codes and status stay as they are."""
    req = await _own(session, requester_id, requisition_id)
    if req.status == "submitted":
        raise PurchaseError(409, "already_submitted", "This request is already raised as a ticket; finance support "
                                                      "will update the address on the ticket.")
    if req.status not in CHANGEABLE:
        raise PurchaseError(409, "conflict", "The delivery address of this request cannot be changed.")
    values = _clean(DELIVERY, raw)
    await _requester(session, identity, requester_id)
    if values["delivery_location"] != req.delivery_location:
        req.delivery_location, req.updated_at = values["delivery_location"], _now()
        publish(session, "p2p.request_updated", requisition_id=str(req.id), requester_id=str(requester_id),
                field="delivery_location")
        log.info("request_updated", extra={"field": "delivery_location"})
    await session.flush()
    return {**await request_view(session, req), "text": f"Delivery address updated to {req.delivery_location}."}


# ---------------------------------------------------------------- stage 4: raise the tickets
async def _ticket_answer(session: AsyncSession, req: Requisition, created: bool) -> dict:
    tickets = {t.ticket_type: t for t in (await session.scalars(
        select(Ticket).where(Ticket.requisition_id == req.id))).all()}
    rt, pt = tickets.get("rt"), tickets.get("procurement")
    if rt is None:   # cannot happen for a submitted request; a clear error instead of a crash
        raise PurchaseError(409, "conflict", "This request has no ticket yet.")
    if req.source == "non_catalogue":
        text = (f"Ticket {rt.ticket_number} is raised. Procurement checks whether the item can be sourced; you "
                "will be told the cost before anything goes for approval.")
    elif req.no_vendor:
        text = (f"Ticket {rt.ticket_number} is raised. No vendor is on record for this item; procurement is finding "
                "vendors, and the cost will be shared for partner approval.")
    elif req.self_approval:
        text = (f"Ticket {rt.ticket_number} is raised. You own this project, so please approve it yourself in your "
                "Approvals tab (self-approval).")
    else:
        text = (f"Ticket {rt.ticket_number} is raised and waits for partner approval; the partner got one email and "
                "sees it in their Approvals tab.")
    return {**await request_view(session, req), "created": created, "ticket_number": rt.ticket_number,
            "ticket_status": rt.status, "procurement_ticket_number": pt.ticket_number if pt else None,
            "assigned": rt.assigned_agent_id is not None, "text": text}


async def confirm(session: AsyncSession, identity: IdentityClient, requester_id: uuid.UUID,
                  requisition_id: uuid.UUID) -> dict:
    req = await _own(session, requester_id, requisition_id)
    if req.status == "submitted":
        return await _ticket_answer(session, req, created=False)   # a retry gets the same ticket (rule 12)
    if req.status == "on_hold_budget":
        raise PurchaseError(409, "on_hold_budget", "This request is on hold because the project budget is short. "
                                                   "Give the codes again once the partner has arranged funds.")
    if req.status != "codes_ok":
        raise PurchaseError(409, "codes_needed", "Please give the project code and task code first.")

    # Everything is checked again: codes, owner and budget may have changed since the codes step.
    person = await _requester(session, identity, requester_id)
    old_project, old_task = await session.get(Project, req.project_id), await session.get(Task, req.task_id)
    result = await CHECK.check_codes(session, identity, old_project.project_code, old_task.task_code)
    if isinstance(result, CHECK.CodeProblem):
        raise await _code_failed(session, req, result, old_project.project_code, old_task.task_code)
    project, task, owner = result.project, result.task, result.owner
    req.partner_id, req.self_approval = project.partner_user_id, project.partner_user_id == requester_id
    if not req.no_vendor:
        budget = await CHECK.check_budget(session, project, req.estimate_total)
        if not budget.ok:
            await _budget_short(session, req, project, budget)
            raise PurchaseError(409, "budget_short", _on_hold_text(project), keep=True)
    if req.source == "non_catalogue":   # P1.7: an RT for procurement to source, no PT ticket
        from app.supervisor import sourcing as SOURCING   # sourcing imports this module
        await SOURCING.raise_sourcing_ticket(session, identity, req, person, project, task)
        return await _ticket_answer(session, req, created=True)

    line, item = await _line_item(session, req)
    approver = "self-approval by the project owner" if req.self_approval else \
        f"{owner.get('full_name')} (project owner)"
    cost = ("no vendor on record, cost not estimated" if req.no_vendor else
            f"estimate {CHECK.inr(req.estimate_total)} excl. GST (vendor range {CHECK.inr(req.estimate_low)} to "
            f"{CHECK.inr(req.estimate_total)}, {len(req.estimate_basis.get('vendors', []))} vendors)")
    work = (f"Purchase request created: {_qty(line.quantity)} {item.unit} {item.name} ({item.item_code}), "
            f"need by {req.need_by.isoformat()}, deliver to {req.delivery_location}. Project {project.project_code} "
            f"/ task {task.task_code}; {cost}. Approver: {approver}.")

    rt = await T.raise_ticket(session, ticket_type="rt", requisition=req)
    target = "awaiting_vendor_details" if req.no_vendor else "awaiting_partner_approval"
    await T.set_status(session, rt, target, by=T.BOT, by_type="bot", reason="requester confirmed the request",
                       on_behalf_of=requester_id)
    await T.add_note(session, rt, "work", work, author_id=T.BOT, author_type="bot", on_behalf_of=requester_id)

    pt = None
    if req.no_vendor:
        pt = await T.raise_ticket(session, ticket_type="procurement", requisition=req)
        await T.link(session, rt, pt, "procurement")
        # Section 5: updates are written to both linked tickets.
        await T.add_note(session, pt, "work", f"Vendor details needed for this item: {item.name} ({item.item_code}). "
                                              f"Linked to {rt.ticket_number}. {work}",
                         author_id=T.BOT, author_type="bot", on_behalf_of=requester_id)
        customer = (f"Your request {rt.ticket_number} is raised for {_qty(line.quantity)} {item.unit} {item.name}. "
                    "No vendor is on record for this item; procurement is finding vendors, and the cost will be "
                    "shared for partner approval.")
    elif req.self_approval:
        customer = (f"Your request {rt.ticket_number} is raised for {_qty(line.quantity)} {item.unit} {item.name}, "
                    f"estimated {CHECK.inr(req.estimate_total)} (GST extra). As the owner of project "
                    f"{project.project_code} you approve it yourself (self-approval) in your Approvals tab.")
    else:
        customer = (f"Your request {rt.ticket_number} is raised for {_qty(line.quantity)} {item.unit} {item.name}, "
                    f"estimated {CHECK.inr(req.estimate_total)} (GST extra). It waits for approval from "
                    f"{owner.get('full_name')}, the partner who owns project {project.project_code}.")
    await T.add_note(session, rt, "customer", customer, author_id=T.BOT, author_type="bot",
                     on_behalf_of=requester_id)

    await T.assign_by_load(session, identity, rt, project_code=project.project_code)

    req.status, req.manager_id, req.updated_at = "submitted", _manager_id(person), _now()
    if not req.no_vendor:
        # Stage 5 starts in the same transaction (P1.6): one email to the owner, the Approvals tab, the timers.
        # With no vendor the partner approves the final quote later (P1.7 / Phase 2 call send_approval then).
        await APPROVAL.send_approval(session, identity, rt, req)
    if req.estimate_trace_id:   # the estimate trace now also points at the ticket and the project
        session.add_all([TraceLink(trace_id=req.estimate_trace_id, entity_type="ticket", entity_id=rt.ticket_number),
                         TraceLink(trace_id=req.estimate_trace_id, entity_type="project",
                                   entity_id=project.project_code)])
    publish(session, "p2p.request_submitted", requisition_id=str(req.id), requester_id=str(requester_id),
            item_code=item.item_code, quantity=_qty(line.quantity), estimate_total=_s(req.estimate_total),
            no_vendor=req.no_vendor, project_code=project.project_code, task_code=task.task_code,
            partner_id=str(project.partner_user_id), self_approval=req.self_approval,
            ticket_number=rt.ticket_number, procurement_ticket_number=pt.ticket_number if pt else None)
    await session.flush()
    return await _ticket_answer(session, req, created=True)
