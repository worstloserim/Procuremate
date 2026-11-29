"""Supervisor, stage 5: partner approval (docs/P2P_DESIGN.md sections 4, 6, 7, 12, 13). Plain rules, no AI.

  send_approval()   one email to the project owner (requester's reporting manager in CC), the approval row and
                    its timers. Reusable: confirm() calls it today; P1.7 calls it for an item that is not in the
                    catalogue once procurement gives the cost (amount=..., amount_basis="final_quote").
  decide()          the owner approves or rejects in the Approvals tab. Identity is asked again at that moment
                    (CLAUDE.md open item): the owner must still be an active partner and still own the project.
                    If not -> exception route (owner decision Q4, 25 Nov): refused, work note for the agent,
                    customer note for the requester, audit event; the timers keep running.
  run_due()         the P2P worker: day 1 and 2 customer notes, on day 3 the ticket closes without approval.
                    One day = 1 day / TIME_SCALE.

A partner who owns the project approves their own request the same way; it is marked self_approval
(owner decision Q1, 25 Nov: no threshold). The finance tracking ticket comes in Phase 4 (owner decision Q2).

Lock order everywhere: approval row -> reminder rows -> ticket row, so the worker and a partner's click never
deadlock, and only one of "approve" and "expire" can win. Nothing here commits except run_due() (one commit per
reminder); routes use commit_or_keep().
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from ff_observability.request_id import new_request_id, set_request_id
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.context.traces import record_trace
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import (Item, PartnerApproval, Project, Reminder, Requisition, RequisitionLine, Task, Ticket)
from app.settings import Settings, get_settings
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.approval")

APPROVE, REJECT = "approve", "reject"
DECIDED = {APPROVE: "approved", REJECT: "rejected"}
MAX_REASON = 500
CHANNEL = "approvals_tab"
DUE_BATCH = 100


def _now() -> datetime:
    return datetime.now(timezone.utc)


def day_length(settings: Settings) -> timedelta:
    """One P2P day. TIME_SCALE=1440 makes it one minute (demos and manual tests)."""
    return timedelta(days=1) / settings.time_scale


def _qty(d: Decimal) -> str:
    return format(d.normalize(), "f")


def sentence(text: str) -> str:
    """A reason inside a note ends with a full stop: 'Budget is for Q4' -> 'Budget is for Q4.' (P1.7 fix)."""
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _ref(person: dict | None) -> dict | None:
    """Identity's {id, full_name, email} or hierarchy answer -> {user_id, email, full_name} for the Mail tool."""
    if not person:
        return None
    return {"user_id": person.get("user_id") or person.get("id"), "email": person.get("email"),
            "full_name": person.get("full_name")}


async def _parts(session: AsyncSession, req: Requisition) -> tuple[RequisitionLine, dict, Project, Task]:
    """The first line, what it asks for (V.line_item: catalogue item or, P1.7, the requester's own words),
    project and task."""
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    item = await session.get(Item, line.item_id) if line.item_id else None
    return (line, V.line_item(line, item), await session.get(Project, req.project_id),
            await session.get(Task, req.task_id))


def _item_text(line: RequisitionLine, item: dict) -> str:
    """'2 each Laptop Dell 5440 (IT001)' or '2 each Ergonomic chair (not in the catalogue)'."""
    where = item["item_code"] if item["in_catalogue"] else "not in the catalogue"
    return f"{_qty(line.quantity)} {item['unit']} {item['item_name']} ({where})"


async def latest_approval(session: AsyncSession, ticket: Ticket, *, lock: bool = False) -> PartnerApproval | None:
    query = (select(PartnerApproval).where(PartnerApproval.ticket_id == ticket.id)
             .order_by(PartnerApproval.round.desc()).limit(1))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


# ---------------------------------------------------------------- send (stage 5 start)
def approval_email(*, ticket: Ticket, requester: dict, line: RequisitionLine, item: dict, project: Project,
                   task: Task, req: Requisition, amount: Decimal, amount_basis: str, self_approval: bool,
                   wait_days: int, extra_lines: list[str] | None = None, round_no: int = 1) -> tuple[str, str]:
    """Subject and body. The ticket number is in the subject so replies can be linked later (section 10).
    P2.3a: round 2 (final quote above the approval) has its own subject."""
    if round_no > 1:
        subject = f"Second approval needed: {ticket.ticket_number} - final price above the approved estimate"
    else:
        subject = f"Approval needed: {ticket.ticket_number} - {_qty(line.quantity)} {item['unit']} {item['item_name']}"
    label = "Final quoted cost" if amount_basis == "final_quote" else "Estimated cost"
    who = ("You raised this request on your own project, so you approve it yourself (self-approval, marked in "
           "the audit trail)." if self_approval else
           f"{requester.get('full_name')} ({requester.get('email')}) asks for your approval as the partner who "
           f"owns project {project.project_code}.")
    body = "\n".join([
        who, "",
        f"Ticket: {ticket.ticket_number}",
        f"Requester: {requester.get('full_name')} ({requester.get('email')})",
        f"Item: {_item_text(line, item)}",
        *([f"Specification: {line.specification}"] if line.specification else []),
        f"{label}: {CHECK.inr(amount)} (prices exclude GST)",
        f"Project / task: {project.project_code} / {task.task_code}",
        f"Need by: {req.need_by.isoformat()}", "",
        *([*extra_lines, ""] if extra_lines else []),     # P2.3: round 2 (final quote > 10% above the approval)
        "Please open FinanceFlow and approve or reject it in the Approvals tab. A rejection needs a reason, which "
        "is shared with the requester.",
        f"This is the only email for this request. Without a decision the ticket closes on day {wait_days}.",
    ])
    return subject, body


async def send_approval(session: AsyncSession, identity: IdentityClient, ticket: Ticket, req: Requisition, *,
                        amount: Decimal | None = None, amount_basis: str = "estimate", round_no: int = 1,
                        now: datetime | None = None, settings: Settings | None = None,
                        extra_lines: list[str] | None = None) -> PartnerApproval:
    """Send the approval request for this ticket (same round again = the saved approval, rule 12).
    The approver is req.partner_id, the project owner checked at the codes / confirm step. Identity is asked for
    the names and addresses (down -> IdentityUnavailable, nothing saved)."""
    existing = await session.scalar(select(PartnerApproval).where(PartnerApproval.ticket_id == ticket.id,
                                                                  PartnerApproval.round == round_no))
    if existing is not None:
        return existing
    amount = req.estimate_total if amount is None else amount
    if amount is None or req.partner_id is None or req.project_id is None:
        raise ValueError("an approval needs an amount, an approving partner and a project")
    settings = settings or get_settings()
    now = now or _now()
    line, item, project, task = await _parts(session, req)
    requester = await identity.hierarchy(req.requester_id) or {}
    partner = await identity.hierarchy(req.partner_id) or {}
    self_approval = req.partner_id == req.requester_id
    day, wait = day_length(settings), settings.approval_wait_days

    approval = PartnerApproval(ticket_id=ticket.id, round=round_no, requisition_id=req.id,
                               partner_id=req.partner_id, requester_id=req.requester_id,
                               requester_name=requester.get("full_name"), self_approval=self_approval,
                               amount=amount, amount_basis=amount_basis, status="pending", sent_at=now,
                               expires_at=now + wait * day)
    session.add(approval)
    await session.flush()
    every = settings.approval_reminder_every_days
    session.add_all([Reminder(kind="approval_reminder", ticket_id=ticket.id, approval_id=approval.id, seq=d,
                              due_at=now + d * day) for d in range(every, wait, every)])
    session.add(Reminder(kind="approval_expiry", ticket_id=ticket.id, approval_id=approval.id, seq=wait,
                         due_at=approval.expires_at))

    subject, body = approval_email(ticket=ticket, requester=requester, line=line, item=item, project=project,
                                   task=task, req=req, amount=amount, amount_basis=amount_basis,
                                   self_approval=self_approval, wait_days=wait, extra_lines=extra_lines,
                                   round_no=round_no)
    manager = _ref(requester.get("reporting_manager"))
    message = await MAIL.send(session, kind="approval_request", to=[_ref(partner) or {}], subject=subject,
                              body=body, cc=[manager] if manager else [], ticket=ticket)

    await T.set_status(session, ticket, "awaiting_partner_approval", by=T.BOT, by_type="bot",
                       reason="approval request sent to the project owner", on_behalf_of=req.requester_id)
    whom = "the requester (self-approval)" if self_approval else f"{partner.get('full_name')} (project owner)"
    await T.add_note(session, ticket, "work",
                     f"Approval request emailed to {whom}, reporting manager in CC; also shown in the Approvals tab. "
                     f"Amount {CHECK.inr(amount)} excl. GST ({amount_basis.replace('_', ' ')}). Without a decision "
                     f"the ticket closes on day {wait}.",
                     author_id=T.BOT, author_type="bot", on_behalf_of=req.requester_id)
    publish(session, "p2p.approval_sent", ticket_number=ticket.ticket_number, approval_id=str(approval.id),
            round=round_no, partner_id=str(req.partner_id), requester_id=str(req.requester_id),
            self_approval=self_approval, amount=str(amount), amount_basis=amount_basis,
            project_code=project.project_code, task_code=task.task_code, channel="email",
            message_id=message.message_id, expires_at=approval.expires_at.isoformat())
    log.info("approval_sent", extra={"ticket": ticket.ticket_number, "self_approval": self_approval})
    return approval


# ---------------------------------------------------------------- the Approvals tab
def approval_view(a: PartnerApproval, summary: dict) -> dict:
    return {"ticket_number": summary["ticket_number"], "ticket_status": summary["status"],
            "approval_status": a.status, "round": a.round, "self_approval": a.self_approval,
            "requester_name": a.requester_name, "item_code": summary["item_code"],
            "item_name": summary["item_name"], "quantity": summary["quantity"], "unit": summary["unit"],
            "need_by": summary["need_by"], "delivery_location": summary["delivery_location"],
            "project_code": summary["project_code"], "task_code": summary["task_code"],
            "amount": str(a.amount) if a.amount is not None else None, "amount_basis": a.amount_basis,
            "sent_at": a.sent_at.isoformat(), "expires_at": a.expires_at.isoformat(),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None, "reason": a.reason,
            "on_hold": a.exception_reason is not None and a.status == "pending"}


async def list_for_partner(session: AsyncSession, partner_id: uuid.UUID, state: str, *,
                           number: str | None = None) -> list[dict]:
    """state: pending | decided. Only the partner's own approvals (section 12). U1: number= narrows to one ticket."""
    query = (V._base().add_columns(PartnerApproval)
             .join(PartnerApproval, PartnerApproval.ticket_id == Ticket.id)
             .where(PartnerApproval.partner_id == partner_id))
    if number is not None:
        wanted = V.normalise_number(number)
        if wanted is None:
            return []
        query = query.where(Ticket.ticket_number == wanted)
    if state == "pending":
        query = query.where(PartnerApproval.status == "pending").order_by(PartnerApproval.sent_at)
    else:
        query = query.where(PartnerApproval.status != "pending").order_by(PartnerApproval.decided_at.desc())
    rows = (await session.execute(query.limit(V.LIST_LIMIT))).all()
    return [await _with_round2(session, row[-1], approval_view(row[-1], V._summary(*row[:-1]))) for row in rows]


async def _with_round2(session: AsyncSession, a: PartnerApproval, view: dict) -> dict:
    """P2.3 (owner decision Q4): a round-2 approval shows the amount approved before, the final quote with and
    without GST, the increase, the vendor, and the agent's reason when it is not the recommended quote."""
    from app.models import Selection
    from app.supervisor import finalise as FIN
    view["round2"] = None
    if a.round > 1:
        s = await session.scalar(select(Selection).where(Selection.reapproval_id == a.id))
        if s is not None:
            view["round2"] = await FIN.round2_view(session, s)
    return view


def _clean_reason(decision: str, reason: str | None) -> str | None:
    reason = " ".join((reason or "").split()) or None
    if decision == REJECT and not reason:
        raise PurchaseError(422, "reason_required", "Please give a reason for the rejection; it is shared with "
                                                    "the requester.")
    if reason and len(reason) > MAX_REASON:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "reason", "message": f"at most {MAX_REASON} characters"}]})
    return reason


async def _exception(session: AsyncSession, ticket: Ticket, approval: PartnerApproval, project: Project,
                     problem: str, actor: uuid.UUID, now: datetime) -> PurchaseError:
    """Exception route (owner decision Q4, 25 Nov). The notes are written once; every refused attempt is an
    audit event. The ticket keeps waiting and the timers keep running (pause + re-send: CLAUDE.md open item)."""
    first = approval.exception_at is None
    if first:
        approval.exception_reason, approval.exception_at = problem, now
        await T.add_note(session, ticket, "work",
                         f"Approval blocked: the approver is no longer an active partner who owns project "
                         f"{project.project_code} ({problem.replace('_', ' ')}). The data admin must fix the "
                         "project owner; finance support please follow up.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        await T.add_note(session, ticket, "customer",
                         f"Your request {ticket.ticket_number} is on hold: the partner who owns project "
                         f"{project.project_code} can no longer approve it, so the project owner must be fixed. "
                         "Finance support and the data admin are on it.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    publish(session, "p2p.approval_exception", ticket_number=ticket.ticket_number, approval_id=str(approval.id),
            partner_id=str(approval.partner_id), project_code=project.project_code, reason=problem,
            by=str(actor), first=first)
    log.warning("approval_exception", extra={"ticket": ticket.ticket_number, "reason": problem})
    return PurchaseError(409, "approval_exception",
                         f"You can no longer approve {ticket.ticket_number}: you are not an active partner who owns "
                         f"project {project.project_code}. Finance support and the data admin have been told.",
                         details={"reason": problem}, keep=True)


async def decide(session: AsyncSession, identity: IdentityClient, actor: uuid.UUID, ticket_number: str,
                 decision: str, reason: str | None = None, now: datetime | None = None) -> dict:
    """approve | reject from the Approvals tab. The same decision again answers unchanged (rule 12)."""
    if decision not in DECIDED:
        raise ValueError("decision must be approve or reject")
    reason = _clean_reason(decision, reason)
    ticket = await V.get_ticket(session, ticket_number)
    approval = await latest_approval(session, ticket, lock=True)
    if approval is None or approval.partner_id != actor:     # someone else's approval is never revealed
        raise PurchaseError(404, "approval_not_found", f"There is no approval for you on {ticket_number}.")
    if approval.status != "pending":
        if approval.status == DECIDED[decision]:
            return {"action": "unchanged", **await _view(session, approval)}
        raise PurchaseError(409, "already_decided", f"{ticket.ticket_number} is already {approval.status}.")
    ticket = await V.get_ticket(session, ticket_number, lock=True)
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {ticket.ticket_number} is {ticket.status}.")
    now = now or _now()
    req = await session.get(Requisition, approval.requisition_id)
    line, item, project, task = await _parts(session, req)

    person = await identity.hierarchy(actor)                  # IdentityUnavailable -> 503, nothing saved
    problem = None
    if person is None or not person.get("is_active") or not person.get("is_partner"):
        problem = "owner_not_partner"
    elif project.partner_user_id != approval.partner_id:
        problem = "owner_changed"
    if problem:
        raise await _exception(session, ticket, approval, project, problem, actor, now)

    status = DECIDED[decision]
    approval.status, approval.decided_by, approval.decided_at = status, str(actor), now
    approval.channel, approval.reason = CHANNEL, reason
    await _cancel_reminders(session, approval, now)
    trace = await record_trace(
        session, kind="partner_decision", trigger=CHANNEL,
        context={"ticket": ticket.ticket_number, "amount": str(approval.amount), "amount_basis": approval.amount_basis,
                 "project_code": project.project_code, "task_code": task.task_code,
                 "requester_id": str(approval.requester_id), "self_approval": approval.self_approval},
        proposal={"ask": "approve_or_reject", "round": approval.round},
        resolution={"decision": status, "reason": F.mask_text(reason), "self_approval": approval.self_approval},
        decided_by=str(actor), decided_by_type="person",
        links=[("ticket", ticket.ticket_number), ("project", project.project_code)]
        + ([("item", item["item_code"])] if item["item_code"] else []))
    approval.trace_id = trace.id
    name = person.get("full_name")
    what = f"{_qty(line.quantity)} {item['unit']} {item['item_name']}"

    if decision == APPROVE:
        how = "self-approved by the project owner" if approval.self_approval else "approved by the project owner"
        await T.set_status(session, ticket, "in_progress", by=str(actor), by_type="person", reason=how)
        if approval.round > 1:          # P2.3a wording for the second approval
            work = f"Second approval (round 2) given by {name}" + (" (self-approval)." if approval.self_approval
                                                                    else ".")
        else:
            work = f"Request {how} ({name}) in the Approvals tab."
        await T.add_note(session, ticket, "work", work, author_id=str(actor), author_type="person")
        customer = (f"You approved your request {ticket.ticket_number} for {what} (self-approval)"
                    if approval.self_approval else
                    f"Your request {ticket.ticket_number} for {what} is approved by {name}")
        from app.supervisor import match as MATCH    # P4.1 (design stage 5): the FT opens at the approval
        await MATCH.ensure_ft(session, ticket, opened_by="approval")
        customer += await _next_step(session, identity, ticket, req, now, approval)
        event = "p2p.approval_self_approved" if approval.self_approval else "p2p.approval_approved"
    else:
        from app.supervisor import finalise as FIN   # P2.3: a rejected round 2 also closes the selection
        await FIN.approval_closed(session, approval, ticket, now)
        await T.set_status(session, ticket, "closed", by=str(actor), by_type="person",
                           reason="rejected by the project owner")
        work = (f"Second approval (round 2) rejected by {name}. Reason: {reason}" if approval.round > 1 else
                f"Request rejected by {name} in the Approvals tab. Reason: {reason}")
        await T.add_note(session, ticket, "work", work, author_id=str(actor), author_type="person")
        customer = (f"Your request {ticket.ticket_number} for {what} was not approved by {name}. "
                    f"Reason: {sentence(reason)} The ticket is closed.")
        event = "p2p.approval_rejected"
    await T.add_note(session, ticket, "customer", customer, author_id=str(actor), author_type="person")
    publish(session, event, ticket_number=ticket.ticket_number, approval_id=str(approval.id),
            partner_id=str(actor), requester_id=str(approval.requester_id), self_approval=approval.self_approval,
            channel=CHANNEL, amount=str(approval.amount), reason=F.mask_text(reason), trace_id=str(trace.id))
    log.info("approval_decided", extra={"ticket": ticket.ticket_number, "decision": status,
                                        "self_approval": approval.self_approval})
    await session.flush()
    return {"action": status, **await _view(session, approval)}


async def _next_step(session: AsyncSession, identity: IdentityClient, ticket: Ticket, req: Requisition,
                     now: datetime, approval: PartnerApproval | None = None) -> str:
    """After approval (P2.1, owner decisions 27 Nov), in the same transaction. Returns the end of the ONE customer
    note: a catalogue request gets its RFQ now; a sourcing RT (P1.7: procurement already gave the vendor and the
    cost) gets no RFQ and waits for the purchase order. P2.3 (A4): a round-2 approval of the final quote -> the
    vendor is selected and the order is placed next (no new RFQ)."""
    from app.supervisor import finalise as FIN  # finalise imports this module
    from app.supervisor import rfq as RFQ    # rfq imports this module

    outcome = (await FIN.reapproved(session, identity, approval, ticket, req, now)
               if approval is not None and approval.round > 1 else None)
    if outcome in PO_SUFFIX:             # P2.4: one note for the approval and the PO
        return PO_SUFFIX[outcome]
    if outcome is not None:
        return ". A vendor is selected and the order is being placed; you will get an update."

    if req.source == "non_catalogue":
        return await _sourcing_next_step(session, identity, ticket, req, now)
    rfq = await RFQ.send_rfqs(session, identity, ticket, req, now=now)
    if rfq.vendors_asked == 0:
        return ". Finance support is arranging vendor quotes; you will get an update."
    return "; we have asked vendors for quotes."


PO_SUFFIX = {"po_raised": ". The purchase order has been raised; please wait for delivery.",
             "fresh_rfq": "."}       # the fresh-RFQ customer note says the rest (P2.5)


async def _sourcing_next_step(session: AsyncSession, identity: IdentityClient, ticket: Ticket, req: Requisition,
                              now: datetime) -> str:
    """P2.5 option A (owner decision Q1, 28 Nov): the partner approved the vendor's QUOTED cost -> the PO now.
    A ticket of the old flow (approved on procurement's price, no quote yet) -> an RFQ to that vendor first."""
    from app.supervisor import finalise as FIN
    from app.supervisor import rfq as RFQ
    from app.supervisor import sourcing as SOURCING
    rfq = await RFQ.latest_rfq(session, ticket, lock=True)
    s = await FIN.get_selection(session, rfq, lock=True) if rfq else None
    if s is not None and s.status == "awaiting_approval":
        outcome = await FIN._ready(session, identity, s, ticket, req, now, get_settings(), by_reapproval=True)
        return PO_SUFFIX.get(outcome, ". A vendor is selected and the order is being placed; you will get an update.")
    try:
        async with session.begin_nested():
            await SOURCING.request_quote(session, identity, ticket, req, now=now)
    except PurchaseError as problem:     # the approval stands; the agent fixes the vendor and asks again
        await T.add_note(session, ticket, "work", f"{problem.message} Then press Request the vendor's quote on the "
                                                  "ticket.", author_id=T.BOT, author_type="bot",
                         on_behalf_of=req.requester_id)
        return ". The vendor's formal quote is requested next; you will get an update."
    log.info("sourcing_quote_after_approval", extra={"ticket": ticket.ticket_number})
    return ". We have asked the vendor for a formal quote; you will get an update."


async def _view(session: AsyncSession, approval: PartnerApproval) -> dict:
    row = (await session.execute(V._base().where(Ticket.id == approval.ticket_id))).one()
    return await _with_round2(session, approval, approval_view(approval, V._summary(*row)))


async def cancel_ticket_reminders(session: AsyncSession, ticket: Ticket, now: datetime) -> int:
    """Every due reminder of a ticket (approval and sourcing ones), e.g. when the requester cancels (P1.7)."""
    result = await session.execute(update(Reminder).where(Reminder.ticket_id == ticket.id, Reminder.status == "due")
                                   .values(status="cancelled", done_at=now))
    return result.rowcount or 0


async def _cancel_reminders(session: AsyncSession, approval: PartnerApproval, now: datetime) -> None:
    await session.execute(update(Reminder).where(Reminder.approval_id == approval.id, Reminder.status == "due")
                          .values(status="cancelled", done_at=now))


# ---------------------------------------------------------------- timers (P2P worker)
async def run_due(session: AsyncSession, now: datetime | None = None, settings: Settings | None = None,
                  limit: int = DUE_BATCH, identity: IdentityClient | None = None, quote_reader=None,
                  po_reader=None, invoice_reader=None) -> int:
    """Run every due reminder; one commit per reminder, so one failure does not undo the others.
    Returns how many reminders did something (cancelled ones are not counted)."""
    from app.supervisor import finalise as FIN        # P2.3: finalise imports this module
    from app.supervisor import quotes as QUOTES       # P2.2: quotes imports rfq, which imports this module
    from app.supervisor import rfq as RFQ             # rfq imports this module (day_length, _ref)
    from app.supervisor import sourcing as SOURCING   # sourcing imports this module (send_approval)

    now = now or _now()
    settings = settings or get_settings()
    from app.supervisor import fresh_rfq as FRESH         # P2.5: fresh quotes when the chosen quote expired
    from app.supervisor import po_replies as PO_REPLIES   # P2.5: the vendor's delivery date and the PO timers
    from app.supervisor import delivery as DELIVERY       # P3.1: the requester's delivery confirmation timers
    from app.supervisor import invoices as INVOICES       # P3.1: read the vendor's invoice
    from app.supervisor import match as MATCH             # P3.2: the p0013 catch-up of the three-way match
    from app.supervisor import payments as PAYMENTS       # P4.1: payment reminder and overdue alert

    due = (await session.execute(select(Reminder.id, Reminder.kind, Reminder.approval_id, Reminder.sourcing_id,
                                        Reminder.rfq_id, Reminder.email_id, Reminder.po_id)
                                 .where(Reminder.status == "due", Reminder.due_at <= now)
                                 .order_by(Reminder.due_at, Reminder.id).limit(limit))).all()
    await session.commit()                         # end the read (nothing pending); one transaction per reminder
    ran = 0
    for reminder_id, kind, approval_id, sourcing_id, rfq_id, email_id, po_id in due:
        set_request_id(new_request_id())           # rule 9: every worker action has a request id
        try:
            if kind in PAYMENTS.KINDS:
                ran += await PAYMENTS.run_one(session, reminder_id, now, settings, identity)
            elif kind in INVOICES.KINDS:
                ran += await INVOICES.run_one(session, reminder_id, now, settings, identity, reader=invoice_reader)
            elif kind in MATCH.KINDS:
                ran += await MATCH.run_one(session, reminder_id, now, settings, identity)
            elif kind in DELIVERY.KINDS:
                ran += await DELIVERY.run_one(session, reminder_id, now, settings, identity)
            elif kind in PO_REPLIES.KINDS:
                ran += await PO_REPLIES.run_one(session, reminder_id, po_id, kind, now, settings, identity,
                                                reader=po_reader)
            elif kind in FRESH.KINDS:
                ran += await FRESH.run_one(session, reminder_id, rfq_id, now, settings, identity)
            elif kind in SOURCING.KINDS:              # P1.7: items that are not in the catalogue
                ran += await SOURCING.run_one(session, reminder_id, sourcing_id, now, settings, identity)
            elif kind in RFQ.KINDS:                 # P2.1: RFQ 18 h vendor reminder and 24 h agent check
                ran += await RFQ.run_one(session, reminder_id, rfq_id, now, settings, identity)
            elif kind in FIN.KINDS:                 # P2.3: the chosen quote expires before the PO
                ran += await FIN.run_one(session, reminder_id, rfq_id, now, settings, identity)
            elif kind in QUOTES.KINDS:              # P2.2: read one vendor reply (model call through Chat)
                ran += await QUOTES.run_one(session, reminder_id, email_id, now, settings, reader=quote_reader,
                                            identity=identity)
            else:
                ran += await _run_one(session, reminder_id, approval_id, now, settings)
            await session.commit()
        except Exception:
            await session.rollback()
            log.exception("reminder_failed", extra={"reminder_id": reminder_id})
    return ran


async def _run_one(session: AsyncSession, reminder_id: int, approval_id: uuid.UUID | None, now: datetime,
                   settings: Settings) -> int:
    approval = None
    if approval_id is not None:
        approval = await session.scalar(select(PartnerApproval).where(PartnerApproval.id == approval_id)
                                        .with_for_update().execution_options(populate_existing=True))
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0                                   # another worker has it, or a decision cancelled it
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id)
                                  .with_for_update().execution_options(populate_existing=True))
    if approval is None or approval.status != "pending" or ticket.status in T.CLOSED:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0

    wait = settings.approval_wait_days
    round2 = approval.round > 1         # P2.3a: round 2 is about the final price (no amounts for the requester)
    if reminder.kind == "approval_reminder":
        text = (f"{ticket.ticket_number}: Your partner has not approved the final price yet; please ask them to "
                f"approve it, otherwise this ticket closes on day {wait}." if round2 else
                f"{ticket.ticket_number}: Your partner has not approved yet; please ask them to approve, "
                f"otherwise this ticket closes on day {wait}.")
        await T.add_note(session, ticket, "customer", text,
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.approval_reminder_sent", ticket_number=ticket.ticket_number,
                approval_id=str(approval.id), day=reminder.seq)
        log.info("approval_reminder_sent", extra={"ticket": ticket.ticket_number, "day": reminder.seq})
    elif reminder.kind == "approval_expiry":
        from app.supervisor import finalise as FIN   # P2.3: an expired round 2 also closes the selection
        approval.status, approval.decided_by, approval.decided_at = "expired", T.BOT, now
        await _cancel_reminders(session, approval, now)
        await FIN.approval_closed(session, approval, ticket, now)
        trace = await record_trace(
            session, kind="partner_decision", trigger="approval_timer",
            context={"ticket": ticket.ticket_number, "sent_at": approval.sent_at.isoformat(), "wait_days": wait},
            proposal={"ask": "approve_or_reject", "round": approval.round},
            resolution={"decision": "expired"}, decided_by=T.BOT, decided_by_type="bot",
            links=[("ticket", ticket.ticket_number)])
        approval.trace_id = trace.id
        await T.set_status(session, ticket, "closed", by=T.BOT, by_type="bot",
                           reason=f"no partner approval in {wait} days", on_behalf_of=ticket.requester_id)
        await T.add_note(session, ticket, "work", f"No partner decision in {wait} days; the ticket is closed "
                                                  "without approval.", author_id=T.BOT, author_type="bot")
        what = "the final price" if round2 else "it"
        await T.add_note(session, ticket, "customer",
                         f"Your request {ticket.ticket_number} is closed because the partner did not approve {what} "
                         f"within {wait} days. You can raise a new request in the chat.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        publish(session, "p2p.approval_expired", ticket_number=ticket.ticket_number, approval_id=str(approval.id),
                partner_id=str(approval.partner_id), requester_id=str(approval.requester_id),
                self_approval=approval.self_approval, trace_id=str(trace.id))
        log.info("approval_expired", extra={"ticket": ticket.ticket_number})
    else:
        raise ValueError(f"unknown reminder kind {reminder.kind}")
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1
