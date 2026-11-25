"""Supervisor stages 1 to 4 (P1.4), called directly with the test session and a fake Identity."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.clients.identity import IdentityUnavailable
from app.models import (DecisionTrace, Requisition, RequisitionLine, Ticket, TicketLink, TicketNote,
                        TicketStatusHistory, TraceLink)
from app.supervisor import purchase as P
from app.tools.errors import PurchaseError
from tests.purchase_data import (events, make_agent, make_item, make_project, make_world, only_these_agents,
                                 request_body, tag)


async def refused(call) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await call
    return error.value


async def tickets_of(session, requisition_id) -> dict:
    rows = (await session.scalars(select(Ticket).where(Ticket.requisition_id == uuid.UUID(requisition_id)))).all()
    return {t.ticket_type: t for t in rows}


async def notes_of(session, ticket) -> list[TicketNote]:
    return (await session.scalars(select(TicketNote).where(TicketNote.ticket_id == ticket.id)
                                  .order_by(TicketNote.id))).all()


@pytest.mark.asyncio
async def test_full_flow_estimate_codes_confirm(session, identity):
    await only_these_agents(session)
    agent = await make_agent(session, identity)
    w = await make_world(session, identity)

    answer, created = await P.start_request(session, identity, w.employee, request_body(w))
    assert created and answer["status"] == "draft" and not answer["no_vendor"]
    assert answer["estimate"] == {"total": "160000.00", "low": "144000.00", "currency": "INR", "gst": "excluded",
                                  "vendors": 3, "lead_time_days": {"min": 5, "max": 7}}
    assert "about ₹1,60,000" in answer["text"] and "₹1,44,000 to ₹1,60,000" in answer["text"]
    assert "Prices exclude GST" in answer["text"] and "approver" not in answer   # no partner name at stage 1
    rid = answer["requisition_id"]
    req = await session.get(Requisition, uuid.UUID(rid))
    assert req.manager_id == w.manager and req.partner_id is None

    checked = await P.check_request_codes(session, identity, w.employee, uuid.UUID(rid),
                                          {"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert checked["status"] == "codes_ok" and checked["budget_ok"] is True and not checked["self_approval"]
    assert checked["approver"]["user_id"] == str(w.partner)
    assert "Shall I send the approval request?" in checked["text"]

    done = await P.confirm(session, identity, w.employee, uuid.UUID(rid))
    assert done["created"] and done["status"] == "submitted" and done["assigned"]
    assert done["ticket_status"] == "awaiting_partner_approval" and done["procurement_ticket_number"] is None
    rt = (await tickets_of(session, rid))["rt"]
    assert rt.ticket_number == done["ticket_number"] and rt.assigned_agent_id == agent
    history = (await session.scalars(select(TicketStatusHistory).where(TicketStatusHistory.ticket_id == rt.id)
                                     .order_by(TicketStatusHistory.id))).all()
    assert [h.new_status for h in history] == ["new", "awaiting_partner_approval"]
    notes = await notes_of(session, rt)
    assert [n.note_type for n in notes] == ["work", "customer", "work"]   # P1.6: + "approval request emailed"
    assert "Approval request emailed" in notes[2].body
    assert w.project.project_code in notes[0].body and notes[1].email_status == "queued"
    assert rt.ticket_number in notes[1].body and "GST extra" in notes[1].body

    # events of each step, and the estimate trace now points at item, vendors, ticket and project
    shown = (await events(session, "p2p.estimate_shown", requisition_id=rid))[0]
    assert shown["estimate_total"] == "160000.00" and shown["quantity"] == "2"
    submitted = (await events(session, "p2p.request_submitted", requisition_id=rid))[0]
    assert submitted["ticket_number"] == rt.ticket_number and submitted["partner_id"] == str(w.partner)
    assert await events(session, "p2p.request_checked", requisition_id=rid)
    trace = await session.get(DecisionTrace, uuid.UUID(shown["trace_id"]))
    assert trace.kind == "estimate_shown" and trace.proposal["estimate_total"] == "160000.00"
    kinds = {(l.entity_type, l.entity_id) for l in (await session.scalars(
        select(TraceLink).where(TraceLink.trace_id == trace.id))).all()}
    assert {("item", w.item.item_code), ("ticket", rt.ticket_number), ("project", w.project.project_code)} <= kinds
    assert sum(1 for k in kinds if k[0] == "vendor") == 3
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == uuid.UUID(rid)))
    assert line.unit_price == Decimal("80000.00") and line.line_total == Decimal("160000.00")


@pytest.mark.asyncio
async def test_approver_is_the_project_owner_not_the_reporting_partner(session, identity):
    """Owner correction, 24 Nov: the employee reports to partner A, the project belongs to partner B."""
    w = await make_world(session, identity)
    other_partner = identity.add(f"other{tag()}@company.com")
    project, task, _ = await make_project(session, other_partner)
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w))
    checked = await P.check_request_codes(session, identity, w.employee, uuid.UUID(answer["requisition_id"]),
                                          {"project_code": project.project_code, "task_code": task.task_code})
    assert checked["status"] == "codes_ok" and checked["approver"]["user_id"] == str(other_partner)
    req = await session.get(Requisition, uuid.UUID(answer["requisition_id"]))
    assert req.partner_id == other_partner and not req.self_approval


@pytest.mark.asyncio
async def test_partner_on_own_project_is_self_approval(session, identity):
    w = await make_world(session, identity)
    answer, _ = await P.start_request(session, identity, w.partner, request_body(w))   # partner has no reporting partner
    checked = await P.check_request_codes(session, identity, w.partner, uuid.UUID(answer["requisition_id"]),
                                          {"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert checked["self_approval"] and "self-approval" in checked["text"]
    done = await P.confirm(session, identity, w.partner, uuid.UUID(answer["requisition_id"]))
    assert done["self_approval"]
    assert (await events(session, "p2p.request_submitted", requisition_id=answer["requisition_id"]))[0][
        "self_approval"] is True


@pytest.mark.asyncio
async def test_no_reporting_partner_and_not_a_partner_is_refused(session, identity):
    w = await make_world(session, identity)
    orphan = identity.add_employee(f"orphan{tag()}@company.com", reporting_partner=None)
    error = await refused(P.start_request(session, identity, orphan, request_body(w)))
    assert (error.status, error.code, error.keep) == (422, "no_reporting_partner", True)
    assert error.message == "No reporting partner is set for you; please ask the data admin."
    assert await events(session, "p2p.request_refused", requester_id=str(orphan))
    assert await session.scalar(select(Requisition).where(Requisition.requester_id == orphan)) is None


@pytest.mark.asyncio
async def test_wrong_code_says_which_and_goes_back_to_draft(session, identity):
    w = await make_world(session, identity)
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w))
    rid = uuid.UUID(answer["requisition_id"])
    good = {"project_code": w.project.project_code, "task_code": w.task.task_code}
    await P.check_request_codes(session, identity, w.employee, rid, good)

    error = await refused(P.check_request_codes(session, identity, w.employee, rid,
                                                {**good, "task_code": "NOPE"}))
    assert error.code == "wrong_code" and error.details == {"which": "task", "reason": "not_found"} and error.keep
    req = await session.get(Requisition, rid)
    assert req.status == "draft" and req.project_id is None
    failed = (await events(session, "p2p.check_failed", requisition_id=str(rid)))[0]
    assert failed["check"] == "task" and failed["task_code"] == "NOPE"
    # confirm now needs good codes first
    assert (await refused(P.confirm(session, identity, w.employee, rid))).code == "codes_needed"


@pytest.mark.asyncio
async def test_short_budget_puts_the_request_on_hold(session, identity):
    w = await make_world(session, identity, budget=Decimal("100000"))
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w))       # estimate 1,60,000
    rid = uuid.UUID(answer["requisition_id"])
    codes = {"project_code": w.project.project_code, "task_code": w.task.task_code}
    checked = await P.check_request_codes(session, identity, w.employee, rid, codes)
    assert checked["status"] == "on_hold_budget" and checked["budget_ok"] is False
    assert "60000" not in checked["text"] and "on hold" in checked["text"]                  # no budget figures
    hold = (await events(session, "p2p.request_on_hold_budget", requisition_id=str(rid)))[0]
    assert hold["shortfall"] == "60000.00" and hold["available"] == "100000.00"
    assert (await refused(P.confirm(session, identity, w.employee, rid))).code == "on_hold_budget"

    w.budget.amount = Decimal("200000")                                                     # partner found funds
    await session.flush()
    assert (await P.check_request_codes(session, identity, w.employee, rid, codes))["status"] == "codes_ok"
    # budget used up again between the codes step and confirm: confirm re-checks and refuses
    w.budget.committed = Decimal("150000")
    await session.flush()
    error = await refused(P.confirm(session, identity, w.employee, rid))
    assert error.code == "budget_short" and error.keep
    assert (await session.get(Requisition, rid)).status == "on_hold_budget"
    assert not await tickets_of(session, str(rid))


@pytest.mark.asyncio
async def test_no_vendor_raises_rt_and_procurement_ticket(session, identity):
    await only_these_agents(session)
    agent = await make_agent(session, identity)
    w = await make_world(session, identity, prices=(), budget=Decimal("0"))   # no budget check without estimate
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w))
    assert answer["no_vendor"] and answer["estimate"] is None and "No vendor is on record" in answer["text"]
    rid = uuid.UUID(answer["requisition_id"])
    checked = await P.check_request_codes(session, identity, w.employee, rid,
                                          {"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert checked["status"] == "codes_ok" and checked["budget_ok"] is None

    done = await P.confirm(session, identity, w.employee, rid)
    tickets = await tickets_of(session, str(rid))
    rt, pt = tickets["rt"], tickets["procurement"]
    assert rt.status == "awaiting_vendor_details" and pt.status == "new"
    assert pt.ticket_number.startswith("PT") and done["procurement_ticket_number"] == pt.ticket_number
    assert rt.assigned_agent_id == agent and pt.assigned_agent_id is None
    link = await session.scalar(select(TicketLink).where(TicketLink.parent_ticket_id == rt.id))
    assert link.child_ticket_id == pt.id and link.link_type == "procurement"
    rt_notes, pt_notes = await notes_of(session, rt), await notes_of(session, pt)
    assert [n.note_type for n in rt_notes] == ["work", "customer"]
    assert "procurement is finding vendors" in rt_notes[1].body
    assert [n.note_type for n in pt_notes] == ["work"] and "Vendor details needed" in pt_notes[0].body


@pytest.mark.asyncio
async def test_retries_return_the_same_request_and_ticket(session, identity):
    w = await make_world(session, identity)
    body = request_body(w)
    first, created = await P.start_request(session, identity, w.employee, body)
    again, created_again = await P.start_request(session, identity, w.employee, body)
    assert created and not created_again and again["requisition_id"] == first["requisition_id"]
    assert again["text"] == first["text"]
    other = identity.add_employee(f"x{tag()}@company.com", reporting_partner=w.partner)
    assert (await refused(P.start_request(session, identity, other, body))).code == "conflict"

    rid = uuid.UUID(first["requisition_id"])
    await P.check_request_codes(session, identity, w.employee, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    one = await P.confirm(session, identity, w.employee, rid)
    two = await P.confirm(session, identity, w.employee, rid)
    assert one["created"] and not two["created"] and one["ticket_number"] == two["ticket_number"]
    assert len(await events(session, "p2p.request_submitted", requisition_id=str(rid))) == 1
    assert (await refused(P.check_request_codes(session, identity, w.employee, rid, {}))).code == "already_submitted"
    # someone else cannot see or use this request
    assert (await refused(P.confirm(session, identity, other, rid))).code == "request_not_found"


@pytest.mark.asyncio
async def test_confirm_rechecks_the_project_owner(session, identity):
    w = await make_world(session, identity)
    answer, _ = await P.start_request(session, identity, w.employee, request_body(w))
    rid = uuid.UUID(answer["requisition_id"])
    await P.check_request_codes(session, identity, w.employee, rid,
                                {"project_code": w.project.project_code, "task_code": w.task.task_code})
    identity.people[w.partner]["is_partner"] = False        # partner role revoked before confirm
    error = await refused(P.confirm(session, identity, w.employee, rid))
    assert error.code == "wrong_code" and error.details["reason"] == "owner_not_partner"
    assert not await tickets_of(session, str(rid))


@pytest.mark.asyncio
async def test_bad_fields_and_items_are_refused(session, identity):
    w = await make_world(session, identity)
    error = await refused(P.start_request(session, identity, w.employee, request_body(
        w, quantity="0", need_by=(date.today() - timedelta(days=1)).isoformat())))
    assert error.code == "invalid_fields"
    assert {e["field"] for e in error.details["errors"]} == {"quantity", "need_by"}
    assert (await refused(P.start_request(session, identity, w.employee, request_body(
        w, quantity="1.2345")))).code == "invalid_fields"
    assert (await refused(P.start_request(session, identity, w.employee, request_body(
        w, item_code="NOPE-X")))).code == "item_not_found"
    inactive = await make_item(session, status="inactive")
    assert (await refused(P.start_request(session, identity, w.employee, request_body(
        w, item_code=inactive.item_code)))).code == "item_inactive"


@pytest.mark.asyncio
async def test_identity_down_fails_closed(session, identity):
    w = await make_world(session, identity)
    identity.down = True
    with pytest.raises(IdentityUnavailable):
        await P.start_request(session, identity, w.employee, request_body(w))
