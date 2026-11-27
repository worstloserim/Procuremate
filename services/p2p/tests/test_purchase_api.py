"""P1.4 routes: Chat-only /internal APIs (service key + token), /my/tickets, /tickets for agents and procurement.
The app uses the test's rolled-back session and a fake Identity."""
import uuid

import httpx
import pytest
import pytest_asyncio
from ff_auth import RoleGrant, UserPrincipal
from sqlalchemy import select

from app.api.master_data import get_identity
from app.core.auth import auth
from app.db import get_session
from app.main import app
from app.models import Requisition
from app.models import Setting
from tests.conftest import TEST_SERVICE_KEY
from tests.purchase_data import (events, make_agent, make_item, make_vendor, make_world, only_these_agents,
                                 request_body, tag)

KEY = {"X-Service-Key": TEST_SERVICE_KEY}


def principal(user_id, *roles):
    return UserPrincipal(user_id, "t@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "t")


@pytest_asyncio.fixture
async def api(session, identity):
    """api(*roles, user_id=None) -> client signed in with those roles. api() = no token."""
    async def same_session():
        yield session

    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[get_identity] = lambda: identity
    clients = []

    def make(*roles, user_id=None):
        if roles:
            uid = user_id or uuid.uuid4()
            app.dependency_overrides[auth.current_user] = lambda: principal(uid, *roles)
        else:
            app.dependency_overrides.pop(auth.current_user, None)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()
    app.dependency_overrides.clear()


async def raise_rt(api, w, user_id=None) -> dict:
    """estimate -> codes -> confirm through the API as the employee; returns the confirm answer."""
    chat = api("employee", user_id=user_id or w.employee)
    r = await chat.post("/internal/requests/estimate", json=request_body(w), headers=KEY)
    assert r.status_code == 201, r.text
    rid = r.json()["requisition_id"]
    r = await chat.post(f"/internal/requests/{rid}/codes", headers=KEY,
                        json={"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert r.status_code == 200, r.text
    r = await chat.post(f"/internal/requests/{rid}/confirm", headers=KEY)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_internal_apis_need_the_service_key_and_a_token(api, session, identity):
    w = await make_world(session, identity)
    chat = api("employee", user_id=w.employee)
    for headers in ({}, {"X-Service-Key": "wrong"}):
        r = await chat.post("/internal/requests/estimate", json=request_body(w), headers=headers)
        assert r.status_code == 403 and r.json()["code"] == "forbidden"
        assert (await chat.get("/internal/items/search?q=lap", headers=headers)).status_code == 403
    r = await api().post("/internal/requests/estimate", json=request_body(w), headers=KEY)
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_chat_flow_through_the_api_and_my_tickets(api, session, identity):
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    chat = api("employee", user_id=w.employee)
    body = request_body(w)
    first = await chat.post("/internal/requests/estimate", json=body, headers=KEY)
    again = await chat.post("/internal/requests/estimate", json=body, headers=KEY)
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["requisition_id"] == first.json()["requisition_id"]
    rid = first.json()["requisition_id"]
    r = await chat.post(f"/internal/requests/{rid}/codes", headers=KEY,
                        json={"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert r.status_code == 200 and r.json()["approver"]["user_id"] == str(w.partner)
    one = await chat.post(f"/internal/requests/{rid}/confirm", headers=KEY)
    two = await chat.post(f"/internal/requests/{rid}/confirm", headers=KEY)
    assert one.status_code == 201 and two.status_code == 200
    assert one.json()["ticket_number"] == two.json()["ticket_number"]

    mine = (await chat.get("/my/tickets")).json()["tickets"]
    assert [t["ticket_number"] for t in mine] == [one.json()["ticket_number"]]
    notes = mine[0]["customer_notes"]
    assert len(notes) == 1 and set(notes[0]) == {"body", "created_at"}        # no work notes, no internals
    assert (await api("employee").get("/my/tickets")).json()["tickets"] == []  # someone else sees nothing


@pytest.mark.asyncio
async def test_refusals_are_audited_even_though_the_answer_is_an_error(api, session, identity):
    w = await make_world(session, identity)
    chat = api("employee", user_id=w.employee)
    rid = (await chat.post("/internal/requests/estimate", json=request_body(w), headers=KEY)).json()["requisition_id"]
    r = await chat.post(f"/internal/requests/{rid}/codes", headers=KEY,
                        json={"project_code": "NOPE-PRJ", "task_code": w.task.task_code})
    assert r.status_code == 422 and r.json()["code"] == "wrong_code"
    assert r.json()["details"] == {"which": "project", "reason": "not_found"} and "request_id" in r.json()
    assert await events(session, "p2p.check_failed", requisition_id=rid)     # committed with keep=True

    orphan = identity.add_employee(f"o{tag()}@company.com", reporting_partner=None)
    r = await api("employee", user_id=orphan).post("/internal/requests/estimate", json=request_body(w), headers=KEY)
    assert r.status_code == 422 and r.json()["message"] == ("No reporting partner is set for you; "
                                                            "please ask the data admin.")
    assert await events(session, "p2p.request_refused", requester_id=str(orphan))


@pytest.mark.asyncio
async def test_identity_down_is_503_and_nothing_is_saved(api, session, identity):
    w = await make_world(session, identity)
    identity.down = True
    body = request_body(w)
    r = await api("employee", user_id=w.employee).post("/internal/requests/estimate", json=body, headers=KEY)
    assert r.status_code == 503 and r.json()["code"] == "identity_unavailable"
    assert await session.scalar(select(Requisition).where(Requisition.request_id == body["request_id"])) is None


@pytest.mark.asyncio
async def test_default_delivery_location_is_the_first_company_address(api, session, identity):
    w = await make_world(session, identity)
    row = await session.get(Setting, "company")
    value = {"legal_name": "X", "gstin": "27AAPFU0939F1ZV", "billing_address": "B", "po_number_format": "PO/{SEQ:5}",
             "delivery_addresses": [{"label": "HQ", "address": "1 Main Road"}]}
    if row is None:
        session.add(Setting(key="company", value=value))
    else:
        row.value = {**row.value, "delivery_addresses": value["delivery_addresses"]}
    await session.flush()
    body = request_body(w)
    body.pop("delivery_location")
    r = await api("employee", user_id=w.employee).post("/internal/requests/estimate", json=body, headers=KEY)
    assert r.status_code == 201 and r.json()["delivery_location"] == "HQ: 1 Main Road"


@pytest.mark.asyncio
async def test_item_search_finds_active_items_with_vendor_counts(api, session, identity):
    word = f"Zq{tag()}"
    item = await make_item(session, name=f"{word} chair")
    await make_vendor(session, item, 100, lead=2)
    await make_vendor(session, item, 120, lead=9)
    await make_vendor(session, item, 90, vendor_status="inactive")
    await make_item(session, name=f"{word} old chair", status="inactive")
    chat = api("employee")
    found = (await chat.get(f"/internal/items/search?q={word.lower()}", headers=KEY)).json()["items"]
    assert [i["item_code"] for i in found] == [item.item_code]
    assert found[0]["active_vendors"] == 2 and found[0]["lead_time_days"] == {"min": 2, "max": 9}
    # % is a literal, not a wildcard
    assert (await chat.get("/internal/items/search?q=%25%25", headers=KEY)).json()["items"] == []
    assert (await chat.get("/internal/items/search?q=a", headers=KEY)).status_code == 422


@pytest.mark.asyncio
async def test_agents_see_all_tickets_procurement_only_pt_tickets(api, session, identity):
    await only_these_agents(session)
    agent = await make_agent(session, identity)
    w = await make_world(session, identity, prices=())                    # no vendor: RT + PT
    done = await raise_rt(api, w)
    rt, pt = done["ticket_number"], done["procurement_ticket_number"]

    finance = api("finance_support_agent", user_id=agent)
    listed = {t["ticket_number"] for t in (await finance.get("/tickets?mine=true")).json()["tickets"]}
    assert listed == {rt}
    detail = (await finance.get(f"/tickets/{rt.lower()}")).json()
    assert detail["status"] == "awaiting_vendor_details" and detail["assigned_agent_id"] == str(agent)
    assert [n["note_type"] for n in detail["notes"]] == ["work", "customer"]
    assert detail["links"] == [{"ticket_number": pt, "ticket_type": "procurement", "link_type": "procurement",
                                "role": "child"}]
    assert [h["new_status"] for h in detail["status_history"]] == ["new", "awaiting_vendor_details"]

    proc = api("procurement")
    # P1.7: procurement also sees the RTs it sources (items not in the catalogue), never other RTs
    seen = (await proc.get("/tickets?type=rt")).json()["tickets"]
    assert all(t["source"] == "non_catalogue" for t in seen) and rt not in {t["ticket_number"] for t in seen}
    assert (await proc.get(f"/tickets/{rt}")).status_code == 404
    assert (await proc.get(f"/tickets/{pt}")).json()["links"][0]["ticket_number"] == rt
    r = await proc.post(f"/tickets/{pt}/notes", json={"note_type": "work", "body": "Vendors by Friday"})
    assert r.status_code == 201 and r.json()["note"]["email_status"] is None
    r = await proc.post(f"/tickets/{pt}/notes", json={"note_type": "customer", "body": "x"})
    assert r.status_code == 403
    assert (await proc.post(f"/tickets/{rt}/reassign", json={"agent_user_id": str(agent),
                                                            "reason": "x"})).status_code == 403

    for role in ("employee", "partner", "data_admin"):
        assert (await api(role).get("/tickets")).status_code == 403

    finance = api("finance_support_agent", user_id=agent)   # the fixture signs in the LAST client's user
    r = await finance.post(f"/tickets/{rt}/notes", json={"note_type": "customer", "body": "We are on it."})
    assert r.status_code == 201 and r.json()["note"]["email_status"] == "queued"
    assert (await finance.get("/tickets/RT0000000")).status_code == 404


@pytest.mark.asyncio
async def test_reassign_through_the_api(api, session, identity):
    await only_these_agents(session)
    first = await make_agent(session, identity)
    w = await make_world(session, identity)
    rt = (await raise_rt(api, w))["ticket_number"]
    second = await make_agent(session, identity)
    finance = api("finance_support_agent", user_id=first)
    r = await finance.post(f"/tickets/{rt}/reassign", json={"agent_user_id": str(second), "reason": "On leave"})
    assert r.status_code == 200 and r.json() == {"action": "reassigned", "ticket_number": rt,
                                                 "assigned_agent_id": str(second)}
    r = await finance.post(f"/tickets/{rt}/reassign", json={"agent_user_id": str(second), "reason": "again"})
    assert r.json()["action"] == "unchanged"
    r = await finance.post(f"/tickets/{rt}/reassign", json={"agent_user_id": str(w.employee), "reason": "x"})
    assert r.status_code == 422 and r.json()["code"] == "is_requester"
