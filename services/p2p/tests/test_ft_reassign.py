"""Owner decision 29 Nov (after P4.1): once the RT is closed or cancelled, an open FT (and its open EX) can be
reassigned on its own, with the same rules as the RT reassign; while the RT is open the FT follows the RT. The new
agent does the payment; the requester check still applies. Every test rolls back."""
from types import SimpleNamespace

import pytest

from app.models import DecisionTrace, Ticket
from app.supervisor import payments as PAY
from app.tools import ticket as T
from app.tools.errors import PurchaseError
from tests.invoice_data import today
from tests.match_data import cases, child, confirm, invoice
from tests.payment_data import fresh, pay, payments_of, ready_world
from tests.purchase_data import events, make_agent
from tests.test_approval_api import api  # noqa: F401  (fixture)
from tests.test_rfq import notes


async def refused(coro) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await coro
    return error.value


@pytest.mark.asyncio
async def test_ft_of_a_closed_rt_moves_on_its_own_and_the_new_agent_pays(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    assert w.rt.status == "closed" and await T.reassignable(session, w.ft)
    assert not await T.reassignable(session, w.rt)                         # a closed RT is not reassigned
    new = await make_agent(session, identity)
    assert await T.reassign(session, identity, w.ft, new, actor=w.agent, reason="agent on leave")
    ft = await fresh(session, w.ft)
    assert ft.assigned_agent_id == new
    assert (await fresh(session, w.rt)).assigned_agent_id == w.agent        # the closed RT keeps its agent
    assert (await notes(session, ft, "work"))[-1].body == "Ticket reassigned. Reason: agent on leave"
    e = (await events(session, "p2p.ticket_assigned", ticket_number=ft.ticket_number))[-1]
    assert (e["from_agent"], e["to_agent"], e["reason"], e["by"]) == (str(w.agent), str(new), "agent on leave",
                                                                      str(w.agent))
    assert (await session.get(DecisionTrace, __import__("uuid").UUID(e["trace_id"]))).kind == "ticket_reassigned"
    # payment actions now belong to the new agent
    error = await refused(pay(session, w))
    assert (error.status, error.code) == (403, "not_assigned_agent")
    assert (await PAY.panel(session, ft, new))["actions"]["record"] is True
    assert (await PAY.panel(session, ft, w.agent))["actions"]["record"] is False
    net = (await PAY.panel(session, ft, new))["payable"]["net"]
    await PAY.record(session, new, ft.ticket_number, paid_on=today().isoformat(), amount_paid=net,
                     utr="UTR98765432", request_id="req-ft-reassign")
    [p] = await payments_of(session, ft)
    assert p.recorded_by == str(new)


@pytest.mark.asyncio
async def test_same_rules_as_the_rt_reassign(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    away = await make_agent(session, identity, status="away")
    no_role = await make_agent(session, identity, role=False)
    assert (await refused(T.reassign(session, identity, w.ft, away, actor=w.agent, reason="x"))).code == \
        "agent_not_available"
    assert (await refused(T.reassign(session, identity, w.ft, no_role, actor=w.agent, reason="x"))).code == \
        "not_finance_agent"
    assert (await refused(T.reassign(session, identity, w.ft, w.employee, actor=w.agent, reason="x"))).code == \
        "is_requester"                                                       # the requester check still applies
    assert not await T.reassign(session, identity, w.ft, w.agent, actor=w.agent, reason="same")
    await pay(session, w)                                                    # paid -> the FT is closed
    other = await make_agent(session, identity)
    assert (await refused(T.reassign(session, identity, await fresh(session, w.ft), other, actor=w.agent,
                                     reason="x"))).code == "ticket_closed"


@pytest.mark.asyncio
async def test_an_open_ex_moves_with_the_ft_once_the_rt_is_closed(session, identity, tmp_path, monkeypatch):
    from tests.invoice_data import invoice_world, ticket_of
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w, unit=70000)
    await confirm(session, identity, w)
    [ex] = await cases(session, w)
    rt = await ticket_of(session, w)
    ft = await child(session, rt, "finance_tracking")
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    new = await make_agent(session, identity)
    assert (await refused(T.reassign(session, identity, ft, new, actor=w.agent, reason="x"))).code == "follows_rt"
    await T.set_status(session, rt, "closed", by=str(w.agent), by_type="person", reason="test: request closed")
    assert await T.reassign(session, identity, ft, new, actor=w.agent, reason="handover")
    assert (await fresh(session, ex_ticket)).assigned_agent_id == new
    assert (await notes(session, ex_ticket, "work"))[-1].body == f"Follows {ft.ticket_number}: reassigned. " \
                                                                  "Reason: handover"
    assert (await refused(T.reassign(session, identity, ex_ticket, w.agent, actor=new, reason="x"))).code == \
        "not_assignable"


@pytest.mark.asyncio
async def test_reassign_route_and_flag(api, session, identity, tmp_path, monkeypatch):  # noqa: F811
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    new = await make_agent(session, identity)
    n = SimpleNamespace(ft=w.ft.ticket_number, rt=w.rt.ticket_number)
    agent = api("finance_support_agent", user_id=w.agent)
    assert (await agent.get(f"/tickets/{n.ft}")).json()["reassignable"] is True
    assert (await agent.get(f"/tickets/{n.rt}")).json()["reassignable"] is False
    r = await agent.post(f"/tickets/{n.ft}/reassign", json={"agent_user_id": str(new), "reason": "On leave"})
    assert r.status_code == 200 and r.json() == {"action": "reassigned", "ticket_number": n.ft,
                                                 "assigned_agent_id": str(new)}
    assert (await api("procurement").post(f"/tickets/{n.ft}/reassign", json={
        "agent_user_id": str(new), "reason": "x"})).status_code == 403
