"""Ticket APIs for finance agents and procurement (docs/P2P_DESIGN.md sections 2, 5, 8, 12; Batch P1.4).

Roles (deny by default):
  finance_support_agent   every P2P ticket: list, detail, work and customer notes, reassign (+ GET /tickets/agents)
  procurement             procurement (PT) tickets: list, detail, work notes. P1.7: also the RTs of items that are
                          not in the catalogue: work and customer notes, and the sourcing actions
                          POST /tickets/{number}/sourcing/wait | not-available | vendor-found
P2.2 (finance agents): POST /tickets/{number}/quotes/{quote_id}/fields/{field} (correct a value with a reason),
POST /tickets/{number}/quotes/{quote_id}/complete, GET /tickets/{number}/attachments/{id} (quote PDF download).
P2.3 (the ASSIGNED finance agent): POST /tickets/{number}/rfq/go-ahead | finalise | budget-recheck.
P2.4 (finance agents): the "po" panel in GET /tickets/{number}, GET /tickets/{number}/po/pdf (download only) and
POST /tickets/{number}/po/retry ("Raise PO again", the assigned agent only).
P2.5: POST /tickets/{number}/po/delivery-date (assigned agent, date + reason) and
POST /tickets/{number}/sourcing/request-quote (assigned agent, old-flow sourcing tickets).
P3.1 (delivery and invoice; finance agents, changes by the ASSIGNED agent only):
  the "delivery" panel in GET /tickets/{number};
  POST /tickets/{number}/invoices/{id}/fields/{field} and /invoices/{id}/lines/{line_no}/{field} (value + reason);
  POST /tickets/{number}/invoices/{id}/reviewed; GET /tickets/{number}/invoices/{id}/pdf (download only);
  POST /tickets/{number}/delivery/record (the requester's answer, recorded on their behalf with a reason).
P3.2 (three-way match; finance agents see FT and EX tickets, changes by the RT's ASSIGNED agent only):
  GET /tickets/{number}: "match" (RT), "exception" (EX), "finance" (FT); list ?type=finance_tracking|exception;
  POST /tickets/{RT}/invoices/{id}/set-aside, /tickets/{RT}/emails/{id}/dismiss (reason);
  POST /tickets/{EX}/exception/resolve | email-vendor | return | delivered | rest-coming | close-undelivered.
P4.1 (payment and close; the FT's ASSIGNED agent only, never the RT's requester):
  GET /tickets/{FT} "finance" gains payable, adjustments, payment, payment_state, actions;
  GET /tickets?payments_due=true (open FTs ready for payment, soonest due first);
  POST /tickets/{FT}/payment/waive | deductions | adjustments/{id}/withdraw (amount and/or reason),
  POST /tickets/{FT}/payment (record), POST /tickets/{FT}/payment/reverse (reason).
P4.2 (finance agents only, read only): GET /tickets/{number} gains "context" (RT: vendor history, past-mismatch
  warning, last paid prices) and "decisions" (RT and FT: the decision traces). Procurement gets null for both.
Through the gateway the path is /api/p2p/tickets/... A ticket the caller may not see answers 404.
"""
import logging
import uuid
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from ff_auth import AuthError, UserPrincipal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import quote_explainer as EXPLAIN
from app.api.master_data import get_identity
from app.clients.identity import IdentityClient, IdentityUnavailable
from app.context import builder as CONTEXT
from app.core.auth import auth
from app.core.wiring import get_store
from app.db import get_session
from app.settings import get_settings
from app.models import EmailAttachment, EmailMessage, FinanceAgent, Requisition, Ticket
from app.supervisor import delivery as DELIVERY
from app.supervisor import exceptions as EXC
from app.supervisor import finalise as FIN
from app.supervisor import fresh_rfq as FRESH
from app.supervisor import invoices as INVOICES
from app.supervisor import match as MATCH
from app.supervisor import payments as PAYMENTS
from app.supervisor import po_replies as PO_REPLIES
from app.supervisor import po_amend as AMEND
from app.supervisor import purchase_order as PO
from app.supervisor import quotes as QUOTES
from app.supervisor import rfq as RFQ
from app.supervisor import sourcing as SOURCING
from app.tickets import views as V
from app.tools import ticket as T
from app.tools.errors import PurchaseError, commit_or_keep

log = logging.getLogger("p2p.tickets")
router = APIRouter(prefix="/tickets", tags=["tickets"])
AGENT, PROCUREMENT = "finance_support_agent", "procurement"
reader = auth.require_role(AGENT, PROCUREMENT)
agent_only = auth.require_role(AGENT)
procurement_only = auth.require_role(PROCUREMENT)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoteBody(Body):
    note_type: Literal["work", "customer"]
    body: str = Field(min_length=1, max_length=4000)


class ReassignBody(Body):
    agent_user_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=500)


def _is_agent(user: UserPrincipal) -> bool:
    return user.has_any_role(AGENT)


async def _is_sourcing(session: AsyncSession, ticket: Ticket) -> bool:
    """An RT for an item that is not in the catalogue (P1.7): procurement works it."""
    if ticket.ticket_type != "rt":
        return False
    req = await session.get(Requisition, ticket.requisition_id)
    return req is not None and req.source == "non_catalogue"


async def _visible(session: AsyncSession, user: UserPrincipal, number: str, *, lock: bool = False) -> Ticket:
    ticket = await V.get_ticket(session, number, lock=lock)
    if not _is_agent(user) and ticket.ticket_type != "procurement" and not await _is_sourcing(session, ticket):
        raise PurchaseError(404, "ticket_not_found", f"Ticket {number} does not exist.")
    return ticket


async def agent_names(identity: IdentityClient) -> dict[str, str]:
    """Names of the finance agents for "Assigned to" (P1.7 manual test: procurement saw raw ids). Fail-soft:
    Identity down -> {} and the page shows "Finance agent"; names are only for reading, nothing is decided."""
    try:
        return {p["id"]: p["full_name"] for p in await identity.finance_agents()}
    except IdentityUnavailable:
        log.warning("agent_names_unavailable")
        return {}


def _with_agent_name(ticket: dict, names: dict[str, str]) -> dict:
    return {**ticket, "assigned_agent_name": names.get(ticket.get("assigned_agent_id") or "")}


@router.get("")
async def list_tickets(ticket_type: Literal["rt", "procurement", "finance_tracking", "exception"] | None =
                       Query(default=None, alias="type"),
                       status: Literal[T.STATUSES] | None = None,   # type: ignore[valid-type]
                       mine: bool = False, include_closed: bool = False, sourcing: bool = False,
                       number: str | None = Query(default=None), payments_due: bool = False,
                       user: UserPrincipal = Depends(reader),
                       session: AsyncSession = Depends(get_session),
                       identity: IdentityClient = Depends(get_identity)) -> dict:
    # Procurement sees its PT tickets and the sourcing RTs (P1.7); finance agents see everything.
    # U1: number= finds one ticket in that same scope ("rt2534" -> RT0002534); not a number -> empty list.
    # Each item carries "attention" flags (what waits for an agent). Read only: no outbox event.
    # P4.1: payments_due=true (finance agents) -> open FTs ready for payment, soonest due first, with due date,
    # net payable and payment_state.
    if payments_due:
        if not _is_agent(user):
            return {"tickets": []}
        ticket_type, status = "finance_tracking", None
    tickets = await V.list_tickets(session, ticket_type=ticket_type, status=status,
                                   agent_id=user.user_id if mine else None, include_closed=include_closed,
                                   procurement_only=not _is_agent(user), sourcing=sourcing, number=number)
    if payments_due:
        tickets = await PAYMENTS.due_list(session, tickets)
    names = await agent_names(identity) if any(t["assigned_agent_id"] for t in tickets) else {}
    return {"tickets": [_with_agent_name(t, names) for t in tickets]}


@router.get("/agents")
async def reassign_choices(user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session),
                           identity: IdentityClient = Depends(get_identity)) -> dict:
    """Who a ticket can be reassigned to (Batch P1.5): active finance agents with the P2P skill whose
    finance_support_agent role Identity still confirms. Identity down -> 503 (fail closed): a list we cannot
    check is not offered. The reassign itself is checked again in T.reassign. Read only: no outbox event."""
    people = {p["id"]: p for p in await identity.finance_agents()}   # IdentityUnavailable -> 503
    agents = (await session.scalars(select(FinanceAgent).where(FinanceAgent.status == "active",
                                                               FinanceAgent.p2p_skill.is_(True))
                                    .order_by(FinanceAgent.created_at))).all()
    return {"agents": [{"user_id": str(a.user_id), "full_name": people[str(a.user_id)]["full_name"],
                        "email": people[str(a.user_id)]["email"]}
                       for a in agents if str(a.user_id) in people]}


@router.get("/{number}")
async def ticket_detail(number: str, user: UserPrincipal = Depends(reader),
                        session: AsyncSession = Depends(get_session),
                        identity: IdentityClient = Depends(get_identity)) -> dict:
    ticket = await _visible(session, user, number)
    detail = await V.ticket_detail(session, ticket)
    agent = _is_agent(user)
    # C1 security fix (owner decision 29 Nov): the RFQ view (vendor ratings, quote prices, the selection) is for
    # finance agents only. Procurement readers of a sourcing RT keep "sourcing" (their own panel), never "rfq".
    if not agent:
        detail["rfq"] = None
    # P2.4: the PO panel is for finance agents only (procurement and the requester never get it)
    detail["po"] = await PO.po_view(session, ticket) if _is_agent(user) else None
    # P3.1: the "Delivery and invoice" panel, finance agents only (invoices may hold bank details in the PDF)
    detail["delivery"] = await INVOICES.delivery_panel(session, ticket) if _is_agent(user) else None
    # P3.2 (finance agents only): the Match panel of an RT, the exception of an EX, the payment view of an FT
    detail["match"] = await MATCH.match_view(session, ticket) if agent and ticket.ticket_type == "rt" else None
    detail["exception"] = (await MATCH.exception_view(session, ticket, user.user_id)
                           if agent and ticket.ticket_type == "exception" else None)
    detail["finance"] = (await MATCH.finance_view(session, ticket)
                         if agent and ticket.ticket_type == "finance_tracking" else None)
    if detail["finance"] is not None:       # P4.1: payable, adjustments, payment, state and the agent's actions
        detail["finance"].update(await PAYMENTS.panel(session, ticket, user.user_id))
    # an open RT, or an open FT of a closed / cancelled RT (owner decision 29 Nov): the Reassign box is shown
    detail["reassignable"] = agent and await T.reassignable(session, ticket)
    # C1: Stop fresh RFQ / Extend quote in the RFQ panel (finance agents only)
    detail["fresh_rfq"] = await FRESH.state(session, ticket) if agent else None
    # P4.2 context builder (finance agents only; advice only, read only): vendor history for the Finalise box, a
    # past-mismatch warning for the Delivery panel, the last paid price, and the decision history (RT and FT).
    detail["context"], detail["decisions"] = (await CONTEXT.ticket_context(session, ticket, detail, identity)
                                              if agent else (None, None))
    names = await agent_names(identity) if detail["assigned_agent_id"] else {}
    return _with_agent_name(detail, names)


async def _add_note(session, user: UserPrincipal, number: str, body: NoteBody) -> dict:
    ticket = await _visible(session, user, number, lock=True)
    sourcing = await _is_sourcing(session, ticket)
    # P1.7: procurement also writes customer notes (updates for the requester) on the RTs it sources.
    if body.note_type == "customer" and not _is_agent(user) and not sourcing:
        raise AuthError(403, "forbidden", "Only finance agents add customer notes.")
    if body.note_type == "customer" and ticket.ticket_type in ("finance_tracking", "exception"):
        raise PurchaseError(422, "work_notes_only", "FT and EX tickets are internal: add customer notes on the RT.")
    note = await T.add_note(session, ticket, body.note_type, body.body.strip(), author_id=str(user.user_id),
                            author_type="person")
    if sourcing and user.has_any_role(PROCUREMENT):
        await SOURCING.procurement_noted(session, ticket)   # an update: no reminder today, the 3-day count restarts
    return {"ticket_number": ticket.ticket_number, "note": V.note_view(note)}


@router.post("/{number}/notes", status_code=201)
async def add_note(number: str, body: NoteBody, user: UserPrincipal = Depends(reader),
                   session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, _add_note(session, user, number, body))


async def _reassign(session, identity, user: UserPrincipal, number: str, body: ReassignBody) -> dict:
    ticket = await _visible(session, user, number, lock=True)
    changed = await T.reassign(session, identity, ticket, body.agent_user_id, actor=user.user_id,
                               reason=body.reason.strip())
    return {"action": "reassigned" if changed else "unchanged", "ticket_number": ticket.ticket_number,
            "assigned_agent_id": str(ticket.assigned_agent_id) if ticket.assigned_agent_id else None}


@router.post("/{number}/reassign")
async def reassign(number: str, body: ReassignBody, user: UserPrincipal = Depends(agent_only),
                   session: AsyncSession = Depends(get_session),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, _reassign(session, identity, user, number, body))


# ---------------------------------------------------------------- P1.7: procurement sources an item
class WaitBody(Body):
    days: int | None = Field(default=None, ge=1, le=SOURCING.MAX_WAIT_DAYS)
    until: str | None = Field(default=None, max_length=10)   # YYYY-MM-DD
    note: str | None = Field(default=None, max_length=500)


class NotAvailableBody(Body):
    reason: str = Field(max_length=500)


class VendorFoundBody(Body):
    vendor_code: str = Field(min_length=1, max_length=30)
    unit_price: str | float = Field()
    lead_time_days: int = Field(ge=0, le=SOURCING.MAX_LEAD_DAYS)
    item_code: str | None = Field(default=None, max_length=30)
    note: str | None = Field(default=None, max_length=500)


@router.post("/{number}/sourcing/wait")
async def sourcing_wait(number: str, body: WaitBody, user: UserPrincipal = Depends(procurement_only),
                        session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, SOURCING.wait(session, user.user_id, number,
                                                       body.model_dump(exclude_none=True)))


@router.post("/{number}/sourcing/not-available")
async def sourcing_not_available(number: str, body: NotAvailableBody, user: UserPrincipal = Depends(procurement_only),
                                 session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, SOURCING.not_available(session, user.user_id, number, body.reason))


@router.post("/{number}/sourcing/vendor-found")
async def sourcing_vendor_found(number: str, body: VendorFoundBody, user: UserPrincipal = Depends(procurement_only),
                                session: AsyncSession = Depends(get_session),
                                identity: IdentityClient = Depends(get_identity)) -> dict:
    """P2.5 (owner decision Q1, option A): the vendor is asked for a formal quote (RFQ to this one vendor)."""
    return await commit_or_keep(session, SOURCING.vendor_found(session, user.user_id, number,
                                                               body.model_dump(exclude_none=True), identity=identity))


@router.post("/{number}/sourcing/request-quote")
async def sourcing_request_quote(number: str, user: UserPrincipal = Depends(agent_only),
                                 session: AsyncSession = Depends(get_session),
                                 identity: IdentityClient = Depends(get_identity)) -> dict:
    """P2.5: a sourcing ticket approved on procurement's price before P2.5 ("waits for the PO", no RFQ): the
    assigned agent asks the vendor for a formal quote; then finalise, budget, 10% rule and the PO as usual."""
    async def run():
        from datetime import datetime, timezone
        ticket = await V.get_ticket(session, number, lock=True)
        FIN._assigned_only(ticket, user.user_id)
        req = await session.get(Requisition, ticket.requisition_id)
        if req.source != "non_catalogue" or ticket.status != "in_progress" or await RFQ.latest_rfq(session, ticket):
            raise PurchaseError(409, "quote_not_due", f"{ticket.ticket_number} is not an approved sourcing ticket "
                                                      "waiting for the vendor's quote.")
        rfq = await SOURCING.request_quote(session, identity, ticket, req, now=datetime.now(timezone.utc),
                                           by=str(user.user_id))
        return {"action": "quote_requested", "ticket_number": ticket.ticket_number, "rfq_round": rfq.round}
    return await commit_or_keep(session, run())


# ---------------------------------------------------------------- P2.2: vendor quotes (finance agents)
class FieldBody(Body):
    value: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=QUOTES.MAX_REASON)


class CompleteBody(Body):
    note: str | None = Field(default=None, max_length=QUOTES.MAX_REASON)


@router.post("/{number}/quotes/{quote_id}/fields/{field}")
async def correct_quote_field(number: str, quote_id: uuid.UUID, field: str, body: FieldBody,
                              user: UserPrincipal = Depends(agent_only),
                              session: AsyncSession = Depends(get_session),
                              identity: IdentityClient = Depends(get_identity)) -> dict:
    """The agent corrects one value with a reason (source = agent, audit event p2p.quote_field_corrected)."""
    async def run():
        ticket = await _visible(session, user, number)
        return await QUOTES.correct_field(session, user.user_id, ticket, quote_id, field, body.value, body.reason,
                                          identity=identity)
    return await commit_or_keep(session, run())


@router.post("/{number}/quotes/{quote_id}/complete")
async def complete_quote(number: str, quote_id: uuid.UUID, body: CompleteBody,
                         user: UserPrincipal = Depends(agent_only),
                         session: AsyncSession = Depends(get_session),
                         identity: IdentityClient = Depends(get_identity)) -> dict:
    async def run():
        ticket = await _visible(session, user, number)
        return await QUOTES.mark_complete(session, user.user_id, ticket, quote_id, body.note, identity=identity)
    return await commit_or_keep(session, run())


# ---------------------------------------------------------------- P2.3: finalise (stage 7), assigned agent only
class FinaliseBody(Body):
    quote_id: uuid.UUID
    reason: str | None = Field(default=None, max_length=FIN.MAX_REASON)


@router.post("/{number}/rfq/go-ahead")
async def rfq_go_ahead(number: str, user: UserPrincipal = Depends(agent_only),
                       session: AsyncSession = Depends(get_session),
                       identity: IdentityClient = Depends(get_identity)) -> dict:
    """"Go ahead with fewer quotes" (from the 24 h check on): the recommendation now."""
    return await commit_or_keep(session, FIN.go_ahead(session, identity, user.user_id, number))


@router.post("/{number}/rfq/finalise")
async def rfq_finalise(number: str, body: FinaliseBody, user: UserPrincipal = Depends(agent_only),
                       session: AsyncSession = Depends(get_session),
                       identity: IdentityClient = Depends(get_identity)) -> dict:
    """The recommended quote, or another one with a reason. Then budget, the 10% rule, ready for the PO."""
    return await commit_or_keep(session, FIN.finalise(session, identity, user.user_id, number, body.quote_id,
                                                      body.reason))


def get_chat():
    """C4: Chat's /internal/llm/json client (tests replace it)."""
    from app.clients.chat import ChatClient
    return ChatClient()


@router.post("/{number}/rfq/explain")
async def rfq_explain(number: str, user: UserPrincipal = Depends(agent_only),
                      session: AsyncSession = Depends(get_session), chat=Depends(get_chat)) -> dict:
    """C4: 2-3 sentences for the agent about the recommendation (any finance agent, read only for the decision).
    The light model gets the facts as Chat's context block; every number, date and % is checked against them,
    else the plain-code text. One explanation per recommendation; nothing is stored while Chat is down."""
    return await commit_or_keep(session, EXPLAIN.explain(session, user.user_id, number, chat=chat))


@router.post("/{number}/rfq/budget-recheck")
async def rfq_budget_recheck(number: str, user: UserPrincipal = Depends(agent_only),
                             session: AsyncSession = Depends(get_session),
                             identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, FIN.budget_recheck(session, identity, user.user_id, number))


# ---------------------------------------------------------------- C1: stop a fresh RFQ (assigned agent only)
class StopFreshBody(Body):
    reason: str = Field(min_length=1, max_length=FRESH.MAX_REASON)
    next: Literal["extend_quote", "close"]


class ExtendQuoteBody(Body):
    valid_until: date
    reason: str = Field(min_length=1, max_length=FRESH.MAX_REASON)


@router.post("/{number}/rfq/stop-fresh")
async def rfq_stop_fresh(number: str, body: StopFreshBody, user: UserPrincipal = Depends(agent_only),
                         session: AsyncSession = Depends(get_session),
                         identity: IdentityClient = Depends(get_identity)) -> dict:
    """Stop the open fresh RFQ with a reason; then ask the old vendor to extend its quote, or close the ticket."""
    return await commit_or_keep(session, FRESH.stop(session, identity, user.user_id, number, body.reason, body.next,
                                                    datetime.now(timezone.utc)))


@router.post("/{number}/rfq/extend-quote")
async def rfq_extend_quote(number: str, body: ExtendQuoteBody, user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session),
                           identity: IdentityClient = Depends(get_identity)) -> dict:
    """The vendor extended the expired quote: the new validity date (and a reason), then the PO is raised."""
    return await commit_or_keep(session, FRESH.extend(session, identity, user.user_id, number, body.valid_until,
                                                      body.reason, datetime.now(timezone.utc), get_settings()))


# ---------------------------------------------------------------- P2.4: purchase order (finance agents)
@router.post("/{number}/po/retry")
async def po_retry(number: str, user: UserPrincipal = Depends(agent_only),
                   session: AsyncSession = Depends(get_session),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    """"Raise PO again" (owner decision Q7): the ASSIGNED agent, after fixing what held the PO. Every check runs
    again, the budget lock included."""
    return await commit_or_keep(session, PO.retry(session, identity, user.user_id, number))


class DeliveryDateBody(Body):
    date: str = Field(min_length=10, max_length=10)        # YYYY-MM-DD
    reason: str = Field(min_length=1, max_length=PO_REPLIES.MAX_REASON)


@router.post("/{number}/po/delivery-date")
async def po_delivery_date(number: str, body: DeliveryDateBody, user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session),
                           identity: IdentityClient = Depends(get_identity)) -> dict:
    """P2.5 (owner decision Q5): the assigned agent sets the vendor's delivery date with a reason (source agent),
    e.g. when the reply needs review or the vendor confirmed by phone."""
    from datetime import date
    try:
        value = date.fromisoformat(body.date)
    except ValueError:
        raise PurchaseError(422, "invalid_fields", "Some fields are not valid.", details={"errors": [
            {"field": "date", "message": "must be a date like 2026-12-05"}]}) from None
    return await commit_or_keep(session, PO_REPLIES.set_date(session, identity, user.user_id, number, value,
                                                             body.reason))


@router.get("/{number}/po/pdf")
async def po_pdf(number: str, revision: int | None = Query(default=None, ge=0),
                 user: UserPrincipal = Depends(agent_only),
                 session: AsyncSession = Depends(get_session)) -> Response:
    """The PO PDF, finance agents only, always as a download (attachment, nosniff, no-store). Read only.
    C3: ?revision=n gives an earlier version (no revision = the current one)."""
    ticket = await V.get_ticket(session, number)
    po = await PO.get_po(session, ticket)
    if po is None:
        raise PurchaseError(404, "po_not_found", f"{ticket.ticket_number} has no purchase order yet.")
    key, name = await AMEND.version_pdf(session, po, po.revision if revision is None else revision)
    data = await get_store().get(key)
    log.info("po_pdf_downloaded", extra={"ticket": ticket.ticket_number, "size": len(data), "revision": revision})
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


# ---------------------------------------------------------------- C3: PO versions (the ASSIGNED agent)
class AmendBody(BaseModel):
    model_config = ConfigDict(extra="allow")       # price / GST / vendor fields get a clear 422 from the rule
    deliver_by: date | None = None
    quantity: str | None = Field(default=None, max_length=20)
    delivery_address: str | None = Field(default=None, max_length=AMEND.MAX_ADDRESS)
    reason: str = Field(min_length=1, max_length=AMEND.MAX_REASON)


@router.post("/{number}/po/amend")
async def po_amend(number: str, body: AmendBody, user: UserPrincipal = Depends(agent_only),
                   session: AsyncSession = Depends(get_session),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    """Deliver by, a lower quantity and/or the delivery address, with a reason, before any invoice or delivery.
    A new PO version (Rev n) is emailed to the vendor; X-Request-ID makes a retry return the same version."""
    return await commit_or_keep(session, AMEND.amend(session, identity, user.user_id, number,
                                                     body.model_dump(exclude_none=True)))


# ---------------------------------------------------------------- P3.1: delivery and invoice
class ReviewedBody(Body):
    note: str | None = Field(default=None, max_length=INVOICES.MAX_REASON)


class DeliveryBody(Body):
    outcome: Literal["received_ok", "damaged", "wrong_item", "short_quantity"]
    received_date: str | None = Field(default=None, max_length=10)      # YYYY-MM-DD, default today (IST)
    quantity_received: str | float | None = Field(default=None)
    description: str | None = Field(default=None, max_length=DELIVERY.MAX_TEXT)


class RecordBody(DeliveryBody):
    reason: str = Field(min_length=1, max_length=DELIVERY.MAX_TEXT)


@router.post("/{number}/invoices/{invoice_id}/fields/{field}")
async def correct_invoice_field(number: str, invoice_id: uuid.UUID, field: str, body: FieldBody,
                                user: UserPrincipal = Depends(agent_only),
                                session: AsyncSession = Depends(get_session)) -> dict:
    """The assigned agent fills or corrects one invoice value with a reason (source agent, audited)."""
    return await commit_or_keep(session, INVOICES.correct_field(session, user.user_id, number, invoice_id, field,
                                                                body.value, body.reason))


@router.post("/{number}/invoices/{invoice_id}/lines/{line_no}/{field}")
async def correct_invoice_line(number: str, invoice_id: uuid.UUID, line_no: int, field: str, body: FieldBody,
                               user: UserPrincipal = Depends(agent_only),
                               session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, INVOICES.correct_line(session, user.user_id, number, invoice_id, line_no,
                                                               field, body.value, body.reason))


@router.post("/{number}/invoices/{invoice_id}/reviewed")
async def invoice_reviewed(number: str, invoice_id: uuid.UUID, body: ReviewedBody,
                           user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session)) -> dict:
    """Mark reviewed: only when every check is ok; the flags then show in grey."""
    return await commit_or_keep(session, INVOICES.mark_reviewed(session, user.user_id, number, invoice_id, body.note))


@router.get("/{number}/invoices/{invoice_id}/pdf")
async def invoice_pdf(number: str, invoice_id: uuid.UUID, user: UserPrincipal = Depends(agent_only),
                      session: AsyncSession = Depends(get_session)) -> Response:
    """The vendor's invoice PDF (owner decision Q2: kept even with bank details): finance agents only, always a
    download (attachment, nosniff, no-store). Read only: no outbox event."""
    from app.models import Invoice
    ticket = await V.get_ticket(session, number)
    invoice = await session.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.ticket_id == ticket.id))
    attachment = await session.scalar(select(EmailAttachment).where(EmailAttachment.email_id == invoice.email_id)
                                      .order_by(EmailAttachment.created_at).limit(1)) if invoice else None
    if attachment is None or not attachment.stored:
        raise PurchaseError(404, "invoice_pdf_not_found", "This invoice has no PDF.")
    data = await get_store().get(attachment.storage_key)
    log.info("invoice_pdf_downloaded", extra={"ticket": ticket.ticket_number, "size": len(data)})
    name = f"{ticket.ticket_number}-invoice-{str(invoice.id)[:8]}.pdf"     # our own name, not the vendor's
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.post("/{number}/delivery/record")
async def delivery_record(number: str, body: RecordBody, user: UserPrincipal = Depends(agent_only),
                          session: AsyncSession = Depends(get_session),
                          identity: IdentityClient = Depends(get_identity)) -> dict:
    """The assigned agent records the requester's answer (e.g. after a phone call), only while there is none."""
    answer = body.model_dump(exclude={"reason"})
    return await commit_or_keep(session, DELIVERY.record(session, identity, user.user_id, number, answer, body.reason))


# ---------------------------------------------------------------- P3.2: three-way match, exceptions
class ReasonBody(Body):
    reason: str = Field(min_length=1, max_length=EXC.MAX_TEXT)


class ReturnBody(Body):
    returned_on: str = Field(min_length=10, max_length=10)            # YYYY-MM-DD
    note: str = Field(min_length=1, max_length=EXC.MAX_TEXT)


@router.post("/{number}/invoices/{invoice_id}/set-aside")
async def invoice_set_aside(number: str, invoice_id: uuid.UUID, body: ReasonBody,
                            user: UserPrincipal = Depends(agent_only),
                            session: AsyncSession = Depends(get_session)) -> dict:
    """A second invoice (no open exception) is set aside with a reason; the match may run now."""
    return await commit_or_keep(session, INVOICES.set_aside(session, user.user_id, number, invoice_id, body.reason))


@router.post("/{number}/emails/{email_id}/dismiss")
async def invoice_email_dismiss(number: str, email_id: uuid.UUID, body: ReasonBody,
                                user: UserPrincipal = Depends(agent_only),
                                session: AsyncSession = Depends(get_session)) -> dict:
    """An invoice email with a wrong PO reference is dismissed with a reason (no longer red)."""
    return await commit_or_keep(session, INVOICES.dismiss_email(session, user.user_id, number, email_id, body.reason))


@router.post("/{number}/exception/resolve")
async def exception_resolve(number: str, body: ReasonBody, user: UserPrincipal = Depends(agent_only),
                            session: AsyncSession = Depends(get_session)) -> dict:
    """Close as resolved (assigned agent, reason): the EX and the RT close; the FT says match not passed."""
    return await commit_or_keep(session, EXC.resolve(session, user.user_id, number, body.reason))


@router.post("/{number}/exception/email-vendor")
async def exception_email_vendor(number: str, user: UserPrincipal = Depends(agent_only),
                                 session: AsyncSession = Depends(get_session),
                                 identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, EXC.email_vendor(session, user.user_id, number, identity))


@router.post("/{number}/exception/return")
async def exception_return(number: str, body: ReturnBody, user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, EXC.record_return(session, user.user_id, number, body.returned_on, body.note))


@router.post("/{number}/exception/delivered")
async def exception_delivered(number: str, body: ReasonBody, user: UserPrincipal = Depends(agent_only),
                              session: AsyncSession = Depends(get_session)) -> dict:
    """The replacement (return) or the rest (short) is delivered: a new confirmation round for the requester."""
    return await commit_or_keep(session, EXC.delivered(session, user.user_id, number, body.reason))


@router.post("/{number}/exception/rest-coming")
async def exception_rest_coming(number: str, user: UserPrincipal = Depends(agent_only),
                                session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, EXC.rest_coming(session, user.user_id, number))


@router.post("/{number}/exception/close-undelivered")
async def exception_close_undelivered(number: str, body: ReasonBody, user: UserPrincipal = Depends(agent_only),
                                      session: AsyncSession = Depends(get_session),
                                      identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, EXC.close_undelivered(session, user.user_id, number, body.reason, identity))


# ---------------------------------------------------------------- P4.1: payment and close (FT, assigned agent only)
class AmountReasonBody(Body):
    amount: str | float = Field()
    reason: str = Field(min_length=1, max_length=PAYMENTS.MAX_TEXT)


class PaymentBody(Body):
    paid_on: str = Field(min_length=10, max_length=10)               # YYYY-MM-DD, not in the future
    amount_paid: str | float = Field()
    utr: str = Field(min_length=1, max_length=40)                    # letters and digits, 6 to 30 (checked)
    note: str | None = Field(default=None, max_length=PAYMENTS.MAX_TEXT)
    difference_reason: str | None = Field(default=None, max_length=PAYMENTS.MAX_TEXT)


@router.post("/{number}/payment/waive")
async def payment_waive(number: str, body: AmountReasonBody, user: UserPrincipal = Depends(agent_only),
                        session: AsyncSession = Depends(get_session)) -> dict:
    """Waive the late penalty, fully or partly, with a reason (design section 6)."""
    return await commit_or_keep(session, PAYMENTS.waive(session, user.user_id, number, body.amount, body.reason))


@router.post("/{number}/payment/deductions")
async def payment_deduction(number: str, body: AmountReasonBody, user: UserPrincipal = Depends(agent_only),
                            session: AsyncSession = Depends(get_session)) -> dict:
    """Another deduction (e.g. TDS, credit note), entered by the agent with a reason; no TDS calculation."""
    return await commit_or_keep(session, PAYMENTS.add_deduction(session, user.user_id, number, body.amount,
                                                                body.reason))


@router.post("/{number}/payment/adjustments/{adjustment_id}/withdraw")
async def payment_withdraw(number: str, adjustment_id: int, body: ReasonBody,
                           user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, PAYMENTS.withdraw(session, user.user_id, number, adjustment_id,
                                                           body.reason))


@router.post("/{number}/payment")
async def payment_record(number: str, body: PaymentBody, user: UserPrincipal = Depends(agent_only),
                         session: AsyncSession = Depends(get_session)) -> dict:
    """Record a payment made in the bank or ERP (the bot never pays). One per FT: a second gets 409; the same
    X-Request-ID again returns the same payment (rule 12)."""
    from ff_observability.request_id import get_request_id
    return await commit_or_keep(session, PAYMENTS.record(
        session, user.user_id, number, paid_on=body.paid_on, amount_paid=body.amount_paid, utr=body.utr,
        note=body.note, difference_reason=body.difference_reason, request_id=get_request_id()))


@router.post("/{number}/payment/reverse")
async def payment_reverse(number: str, body: ReasonBody, user: UserPrincipal = Depends(agent_only),
                          session: AsyncSession = Depends(get_session)) -> dict:
    """Correct a mistake: the payment is marked reversed, the budget is undone and the FT reopens."""
    return await commit_or_keep(session, PAYMENTS.reverse(session, user.user_id, number, body.reason))


@router.get("/{number}/attachments/{attachment_id}")
async def download_attachment(number: str, attachment_id: uuid.UUID, user: UserPrincipal = Depends(reader),
                              session: AsyncSession = Depends(get_session)) -> Response:
    """A vendor's quote PDF, only for staff who can see the ticket (owner decision B2). Always a download
    (Content-Disposition: attachment), never shown inline in the browser. Read only: no outbox event."""
    ticket = await _visible(session, user, number)
    found = (await session.execute(select(EmailAttachment, EmailMessage)
                                   .join(EmailMessage, EmailMessage.id == EmailAttachment.email_id)
                                   .where(EmailAttachment.id == attachment_id,
                                          EmailMessage.ticket_id == ticket.id))).first()
    if found is None:
        raise PurchaseError(404, "attachment_not_found", "This file does not belong to the ticket.")
    attachment = found[0]
    if found[1].kind == INVOICES.KIND and not _is_agent(user):    # P3.1 (Q2): invoice PDFs, finance agents only
        raise PurchaseError(404, "attachment_not_found", "This file does not belong to the ticket.")
    if not attachment.stored:
        raise PurchaseError(404, "attachment_not_stored",
                            "This PDF was not stored because it contained bank details; only its hash is kept.")
    data = await get_store().get(attachment.storage_key)
    log.info("attachment_downloaded", extra={"ticket": ticket.ticket_number, "size": len(data)})
    name = f"{ticket.ticket_number}-quote-{str(attachment.id)[:8]}.pdf"   # our own name, not the vendor's
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
