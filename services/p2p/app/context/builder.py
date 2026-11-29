"""Context builder (Batch P4.2; docs/P2P_DESIGN.md section 10 "Context layer", subsection "Context builder").

Plain code that reads past data and returns short facts for FINANCE AGENTS only (GET /tickets/{n}):
  rating_inputs()      paid orders, on time, first match passed, exceptions per vendor (the P4.1 rating inputs; the
                       rating itself, payments.rate_vendor, uses this same function, so the two always agree)
  vendor_history()     the rating inputs + the current rating + failed matches in the last 6 months
  last_paid_prices()   the unit price (excl. GST) of the latest PAID orders of a catalogue item
  decision_history()   the decision traces of a ticket and its linked tickets: who decided what, when and why
  ticket_context()     what the ticket page shows (Finalise box, Delivery and invoice panel, the estimate line)

Advice and evidence only: nothing here approves, selects, matches or pays, nothing here writes (so there is no
outbox event), and nothing is sent to a model (no prompt change; middleware step 3 is not built yet).
"""
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient, IdentityUnavailable
from app.tools import check as CHECK
from app.models import (DecisionTrace, PurchaseOrder, Requisition, RequisitionLine, Ticket, TicketLink, TraceLink,
                        Vendor)

MISMATCH_MONTHS = 6
LAST_PRICES = 3
MAX_DECISIONS = 50
NO_TICKET = uuid.UUID(int=0)     # "exclude no ticket"


@dataclass
class RatingInputs:
    orders: int = 0          # live (recorded, not reversed) payments
    on_time: int = 0         # of those, 0 penalty days
    first_pass: int = 0      # the RT's first three-way match passed
    exceptions: int = 0      # exception (EX) cases on those RTs


# ---------------------------------------------------------------- vendor facts
async def rating_inputs(session: AsyncSession, vendor_ids: list[uuid.UUID]) -> dict[uuid.UUID, RatingInputs]:
    """One pass for many vendors (no query per order)."""
    out = {v: RatingInputs() for v in vendor_ids}
    if not vendor_ids:
        return out
    rows = (await session.execute(text(
        "SELECT p.vendor_id, p.rt_ticket_id, p.days_late, "
        "       (SELECT m.passed FROM match_results m WHERE m.ticket_id = p.rt_ticket_id "
        "        ORDER BY m.created_at LIMIT 1) AS first_passed, "
        "       (SELECT count(*) FROM exceptions e WHERE e.rt_ticket_id = p.rt_ticket_id) AS exceptions "
        "FROM payments p WHERE p.status = 'recorded' AND p.vendor_id = ANY(:ids)"), {"ids": list(vendor_ids)})).all()
    for vendor_id, _rt, days_late, first_passed, exceptions in rows:
        r = out[vendor_id]
        r.orders += 1
        r.on_time += 1 if days_late == 0 else 0
        r.first_pass += 1 if first_passed else 0
        r.exceptions += exceptions
    return out


async def mismatches(session: AsyncSession, vendor_ids: list[uuid.UUID], *,
                     exclude_ticket: uuid.UUID | None = None) -> dict[uuid.UUID, dict]:
    """Requests (RTs) of each vendor whose three-way match failed in the last 6 months, and the latest date."""
    out = {v: {"count": 0, "last_at": None} for v in vendor_ids}
    if not vendor_ids:
        return out
    rows = (await session.execute(text(
        "SELECT po.vendor_id, count(DISTINCT m.ticket_id), max(m.created_at) FROM match_results m "
        "JOIN purchase_orders po ON po.id = m.po_id "
        "WHERE NOT m.passed AND po.vendor_id = ANY(:ids) "
        f"AND m.created_at >= now() - interval '{MISMATCH_MONTHS} months' "
        "AND m.ticket_id <> :skip GROUP BY po.vendor_id"),
        {"ids": list(vendor_ids), "skip": exclude_ticket or NO_TICKET})).all()
    for vendor_id, n, last_at in rows:
        out[vendor_id] = {"count": n, "last_at": last_at.isoformat() if last_at else None}
    return out


async def vendor_history(session: AsyncSession, vendors: list[Vendor], *,
                         exclude_ticket: uuid.UUID | None = None) -> dict[str, dict]:
    """{vendor_code: {paid_orders, on_time, first_match_passed, exceptions, rating, mismatches_6m, last_mismatch_at}}"""
    ids = [v.id for v in vendors]
    inputs = await rating_inputs(session, ids)
    missed = await mismatches(session, ids, exclude_ticket=exclude_ticket)
    return {v.vendor_code: {"paid_orders": inputs[v.id].orders, "on_time": inputs[v.id].on_time,
                            "first_match_passed": inputs[v.id].first_pass, "exceptions": inputs[v.id].exceptions,
                            "rating": str(v.rating) if v.rating is not None else None,
                            "mismatches_6m": missed[v.id]["count"], "last_mismatch_at": missed[v.id]["last_at"]}
            for v in vendors}


async def last_paid_prices(session: AsyncSession, item_id: uuid.UUID | None, limit: int = LAST_PRICES) -> list[dict]:
    """Unit price excl. GST from the POs of paid orders of this catalogue item, newest payment first."""
    if item_id is None:          # an item that is not in the catalogue has no history to compare
        return []
    rows = (await session.execute(text(
        "SELECT pl.unit_price, v.vendor_code, pay.paid_on FROM po_lines pl "
        "JOIN purchase_orders po ON po.id = pl.po_id "
        "JOIN payments pay ON pay.po_id = po.id AND pay.status = 'recorded' "
        "JOIN vendors v ON v.id = po.vendor_id "
        "WHERE pl.item_id = :item ORDER BY pay.paid_on DESC, pay.recorded_at DESC LIMIT :n"),
        {"item": item_id, "n": limit})).all()
    return [{"unit_price": str(price), "vendor_code": code, "paid_on": paid_on.isoformat()}
            for price, code, paid_on in rows]


# ---------------------------------------------------------------- decision history
async def _family(session: AsyncSession, ticket: Ticket) -> list[str]:
    """The request and every ticket linked under it (PT, FT, EX), whichever of them was opened."""
    root = ticket
    for _ in range(2):                    # EX -> FT -> RT at most
        parent = await session.scalar(select(Ticket).join(TicketLink, TicketLink.parent_ticket_id == Ticket.id)
                                      .where(TicketLink.child_ticket_id == root.id))
        if parent is None:
            break
        root = parent
    numbers, todo = [root.ticket_number], [root.id]
    while todo:
        children = (await session.execute(select(Ticket.id, Ticket.ticket_number)
                                           .join(TicketLink, TicketLink.child_ticket_id == Ticket.id)
                                           .where(TicketLink.parent_ticket_id.in_(todo)))).all()
        todo = [c for c, n in children if n not in numbers]
        numbers += [n for _, n in children if n not in numbers]
    return numbers


async def people_names(identity: IdentityClient | None) -> dict[str, str]:
    """Names of finance agents, partners and procurement users (the people who decide). Fail-soft: Identity down
    -> {} and the page shows a plain fallback; names are only for reading."""
    names: dict[str, str] = {}
    if identity is None:
        return names
    for call in (identity.finance_agents, identity.partners, identity.procurement_users):
        try:
            names.update({p["id"]: p["full_name"] for p in await call()})
        except (IdentityUnavailable, AttributeError):
            continue
    return names


def _money(value) -> str:
    """C1: Indian grouping in plain text, "Rs 1,67,000" (paise only when not .00)."""
    if value in (None, ""):
        return "an amount"
    try:
        return "Rs " + CHECK.inr(Decimal(str(value))).removeprefix("₹")
    except (InvalidOperation, ValueError):
        return "an amount"


def _day(value) -> str:
    """C1: "2026-11-29" -> "29 Nov 2026" (anything else as it is)."""
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%d %b %Y").lstrip("0")
    except ValueError:
        return str(value) if value else "a date"


def what_text(kind: str, proposal: dict, resolution: dict, names: dict[str, str]) -> str:
    """One plain line per decision. Fixed fields only (no UTR, no email, no address)."""
    p, r = proposal or {}, resolution or {}
    agent = lambda key: names.get(str(r.get(key) or ""), "a finance agent")  # noqa: E731
    if kind == "estimate_shown":
        return f"Estimate shown: {_money(p.get('estimate_total'))} (excl. GST)"
    if kind == "ticket_assigned":
        return f"Assigned by load to {agent('agent')}" if r.get("assigned") else "No finance agent was available"
    if kind == "ticket_reassigned":
        return f"Reassigned to {agent('agent')}"
    if kind == "partner_decision":
        decision = r.get("decision", "decided")
        round_no = p.get("round")
        suffix = f" (round {round_no})" if round_no and round_no > 1 else ""
        if decision == "expired":
            return f"No partner decision in time; the request closed{suffix}"
        return f"Partner {'self-approved' if r.get('self_approval') and decision == 'approved' else decision}{suffix}"
    if kind == "sourcing_result":
        if r.get("result") == "vendor_found":
            return f"Procurement found vendor {r.get('vendor_code')} at {_money(r.get('unit_price'))} per unit"
        return "Procurement: the item is not available"
    if kind == "quote_recommended":
        return f"Bot recommended {p.get('vendor_code')} at {_money(p.get('amount_excl_gst'))} (excl. GST)"
    if kind == "quote_finalised":
        other = "" if r.get("followed_recommendation") else " (not the recommended quote)"
        return f"Quote finalised: {r.get('vendor_code')} at {_money(r.get('amount_excl_gst'))} (excl. GST){other}"
    if kind == "match_result":
        return "Three-way match passed" if r.get("passed") else "Three-way match failed"
    if kind == "exception_resolved":
        return "Exception closed by the agent's decision (match not passed)"
    if kind == "penalty_waived":
        return f"Late-delivery penalty waived: {_money(r.get('waived'))}"
    if kind == "payment_recorded":
        return f"Payment recorded: {_money(r.get('paid'))} paid on {_day(r.get('paid_on'))}"
    if kind == "payment_reversed":
        return "Payment reversed"
    return kind.replace("_", " ").capitalize()


async def decision_history(session: AsyncSession, ticket: Ticket, names: dict[str, str]) -> list[dict]:
    numbers = await _family(session, ticket)
    traces = (await session.scalars(
        select(DecisionTrace).where(DecisionTrace.id.in_(
            select(TraceLink.trace_id).where(TraceLink.entity_type == "ticket", TraceLink.entity_id.in_(numbers))))
        .order_by(DecisionTrace.created_at.desc(), DecisionTrace.id).limit(MAX_DECISIONS))).all()
    out = []
    for t in traces:
        if t.decided_by_type == "bot":
            who = "Bot"
        else:
            who = names.get(t.decided_by, "A person (name not available)")
        reason = (t.resolution or {}).get("reason")
        out.append({"kind": t.kind, "at": t.created_at.isoformat(), "who": who, "by_type": t.decided_by_type,
                    "what": what_text(t.kind, t.proposal, t.resolution, names),
                    "reason": reason if isinstance(reason, str) and reason else None})
    return out


# ---------------------------------------------------------------- what the ticket page gets
async def ticket_context(session: AsyncSession, ticket: Ticket, detail: dict,
                         identity: IdentityClient | None) -> tuple[dict | None, list[dict] | None]:
    """(context, decisions) for GET /tickets/{n}. Finance agents only (the caller checks the role).
    context: vendors (Finalise box), vendor_warning (Delivery and invoice panel), last_paid (next to the estimate).
    decisions: RT and FT only."""
    context = None
    if ticket.ticket_type == "rt":
        context = {"vendors": {}, "vendor_warning": None, "last_paid": []}
        codes = [v["vendor_code"] for v in ((detail.get("rfq") or {}).get("vendors") or [])]
        if codes:
            vendors = (await session.scalars(select(Vendor).where(Vendor.vendor_code.in_(codes)))).all()
            context["vendors"] = await vendor_history(session, list(vendors))
        po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id))
        if po is not None:
            vendor = await session.get(Vendor, po.vendor_id)
            missed = (await mismatches(session, [vendor.id], exclude_ticket=ticket.id))[vendor.id]
            if missed["count"]:
                context["vendor_warning"] = {"vendor_code": vendor.vendor_code, "mismatches_6m": missed["count"],
                                             "last_mismatch_at": missed["last_at"], "months": MISMATCH_MONTHS}
        item_id = await session.scalar(select(RequisitionLine.item_id).join(
            Requisition, Requisition.id == RequisitionLine.requisition_id)
            .where(Requisition.id == ticket.requisition_id, RequisitionLine.line_no == 1))
        context["last_paid"] = await last_paid_prices(session, item_id)
    decisions = None
    if ticket.ticket_type in ("rt", "finance_tracking"):
        decisions = await decision_history(session, ticket, await people_names(identity))
    return context, decisions
