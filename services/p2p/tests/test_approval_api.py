"""P1.6 routes: /approvals (partners) and /mail/simulator/messages (admins)."""
import uuid

import httpx
import pytest
import pytest_asyncio

from app.api.master_data import get_identity
from app.core.auth import auth
from app.db import get_session
from app.main import app
from tests.purchase_data import make_agent, make_world, only_these_agents
from tests.test_purchase_api import principal, raise_rt


@pytest_asyncio.fixture
async def api(session, identity):
    """api(*roles, user_id=None) -> client signed in with those roles (same as test_purchase_api)."""
    async def same_session():
        yield session

    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[get_identity] = lambda: identity
    clients = []

    def make(*roles, user_id=None):
        uid = user_id or uuid.uuid4()
        app.dependency_overrides[auth.current_user] = lambda: principal(uid, *roles)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_partner_approvals_tab_approve_and_reject(api, session, identity):
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    first = await raise_rt(api, w)
    second = await raise_rt(api, w)
    assert "Approvals tab" in first["text"]

    partner = api("employee", "partner", user_id=w.partner)
    pending = (await partner.get("/approvals")).json()["approvals"]
    assert {a["ticket_number"] for a in pending} == {first["ticket_number"], second["ticket_number"]}
    assert all(a["approval_status"] == "pending" for a in pending)

    r = await partner.post(f"/approvals/{first['ticket_number']}/approve")
    assert r.status_code == 200 and r.json()["action"] == "approved" and r.json()["ticket_status"] == "in_progress"
    r = await partner.post(f"/approvals/{second['ticket_number']}/reject", json={})
    assert r.status_code == 422
    r = await partner.post(f"/approvals/{second['ticket_number']}/reject", json={"reason": "  "})
    assert r.status_code == 422 and r.json()["code"] == "reason_required"
    r = await partner.post(f"/approvals/{second['ticket_number']}/reject", json={"reason": "Budget is for Q4"})
    assert r.status_code == 200 and r.json()["ticket_status"] == "closed"

    assert (await partner.get("/approvals")).json()["approvals"] == []
    decided = (await partner.get("/approvals?state=decided")).json()["approvals"]
    assert {a["approval_status"] for a in decided} == {"approved", "rejected"}

    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    rejected = next(t for t in mine if t["ticket_number"] == second["ticket_number"])
    assert "Budget is for Q4" in rejected["customer_notes"][-1]["body"]


@pytest.mark.asyncio
async def test_approvals_are_for_partners_only(api, session, identity):
    w = await make_world(session, identity)
    ticket = (await raise_rt(api, w))["ticket_number"]
    employee = api("employee", user_id=w.employee)
    assert (await employee.get("/approvals")).status_code == 403
    assert (await employee.post(f"/approvals/{ticket}/approve")).status_code == 403
    other = api("partner", user_id=identity.add("p2@company.com"))
    assert (await other.get("/approvals")).json()["approvals"] == []
    assert (await other.post(f"/approvals/{ticket}/approve")).status_code == 404


@pytest.mark.asyncio
async def test_exception_route_answers_409_and_keeps_the_record(api, session, identity):
    w = await make_world(session, identity)
    ticket = (await raise_rt(api, w))["ticket_number"]
    identity.people[w.partner]["is_active"] = False
    r = await api("partner", user_id=w.partner).post(f"/approvals/{ticket}/approve")
    assert r.status_code == 409 and r.json()["code"] == "approval_exception"
    notes = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"][0]["customer_notes"]
    assert "project owner must be fixed" in notes[-1]["body"]


@pytest.mark.asyncio
async def test_agent_view_shows_the_next_due_reminder(api, session, identity):
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    ticket = (await raise_rt(api, w))["ticket_number"]
    agent = api("finance_support_agent")
    detail = (await agent.get(f"/tickets/{ticket}")).json()
    assert detail["next_due_reminder"] is not None
    listed = next(t for t in (await agent.get("/tickets")).json()["tickets"] if t["ticket_number"] == ticket)
    assert listed["next_due_reminder"] == detail["next_due_reminder"]


@pytest.mark.asyncio
async def test_mail_simulator_page_for_admins(api, session, identity):
    w = await make_world(session, identity)
    ticket = (await raise_rt(api, w))["ticket_number"]
    for role in ("finance_support_agent", "data_admin", "finance_admin", "auditor"):
        r = await api(role).get("/mail/simulator/messages?limit=200")
        assert r.status_code == 200, role
        mine = [m for m in r.json()["messages"] if m["ticket_number"] == ticket]
        assert len(mine) == 1 and mine[0]["kind"] == "approval_request"
        assert mine[0]["to"] == [identity.people[w.partner]["email"]] and mine[0]["status"] == "sent"
    for role in ("employee", "partner", "procurement"):
        assert (await api(role).get("/mail/simulator/messages")).status_code == 403
