"""P1.7 routes: Chat's /internal/requests/sourcing, procurement's sourcing actions on /tickets, the requester's
/my/tickets/{number}/confirm-cost and /cancel."""
import uuid

import pytest

from tests.purchase_data import make_agent, make_vendor, make_world, only_these_agents
from tests.test_approval_api import api  # noqa: F401  (the api fixture)
from tests.test_purchase_api import KEY, raise_rt
from tests.test_sourcing import sourcing_body


async def raise_sourcing_rt(api, w) -> str:  # noqa: F811
    chat = api("employee", user_id=w.employee)
    r = await chat.post("/internal/requests/sourcing", json=sourcing_body(), headers=KEY)
    assert r.status_code == 201, r.text
    rid = r.json()["requisition_id"]
    r = await chat.post(f"/internal/requests/{rid}/codes", headers=KEY,
                        json={"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert r.status_code == 200, r.text
    r = await chat.post(f"/internal/requests/{rid}/confirm", headers=KEY)
    assert r.status_code == 201, r.text
    return r.json()["ticket_number"]


@pytest.mark.asyncio
async def test_internal_sourcing_needs_the_service_key(api, session, identity):  # noqa: F811
    w = await make_world(session, identity)
    r = await api("employee", user_id=w.employee).post("/internal/requests/sourcing", json=sourcing_body())
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_procurement_sees_sourcing_rts_but_not_catalogue_rts(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    identity.add_procurement("buyer.api@company.com")
    sourcing = await raise_sourcing_rt(api, w)
    catalogue = (await raise_rt(api, w))["ticket_number"]
    buyer = api("procurement")
    listed = {t["ticket_number"] for t in (await buyer.get("/tickets?sourcing=true")).json()["tickets"]}
    assert sourcing in listed and catalogue not in listed
    everything = {t["ticket_number"] for t in (await buyer.get("/tickets")).json()["tickets"]}
    assert sourcing in everything and catalogue not in everything
    assert (await buyer.get(f"/tickets/{catalogue}")).status_code == 404
    detail = (await buyer.get(f"/tickets/{sourcing}")).json()
    assert detail["status"] == "awaiting_procurement" and detail["source"] == "non_catalogue"
    assert detail["item_name"] == "Ergonomic chair" and detail["sourcing"]["status"] == "open"

    # customer notes: yes on the sourcing RT, no on a catalogue RT
    r = await buyer.post(f"/tickets/{sourcing}/notes", json={"note_type": "customer", "body": "Checking 3 vendors"})
    assert r.status_code == 201
    r = await buyer.post(f"/tickets/{catalogue}/notes", json={"note_type": "customer", "body": "x"})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_procurement_sees_the_agent_name_and_identity_down_is_soft(api, session, identity):  # noqa: F811
    """P1.7 manual test fix 1: names, never raw ids, for procurement too."""
    await only_these_agents(session)
    agent = await make_agent(session, identity)
    w = await make_world(session, identity)
    identity.add_procurement("buyer.names@company.com")
    number = await raise_sourcing_rt(api, w)
    name = identity.people[agent]["full_name"]
    listed = next(t for t in (await api("procurement").get("/tickets?sourcing=true")).json()["tickets"]
                  if t["ticket_number"] == number)
    assert listed["assigned_agent_id"] == str(agent) and listed["assigned_agent_name"] == name
    assert (await api("procurement").get(f"/tickets/{number}")).json()["assigned_agent_name"] == name

    identity.down = True                        # names are fail-soft: the page still loads, without a name
    r = await api("procurement").get(f"/tickets/{number}")
    assert r.status_code == 200 and r.json()["assigned_agent_name"] is None
    r = await api("procurement").get("/tickets?sourcing=true")
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_vendor_found_then_the_requester_confirms_on_my_requests(api, session, identity):  # noqa: F811
    from app.models import Ticket
    from app.supervisor import approval as A
    from app.supervisor import finalise as FIN
    from sqlalchemy import select
    from tests.quote_data import FakeChat, now_plus, reader, reply
    from tests.test_sourcing import vendor_quote
    await only_these_agents(session)
    agent = await make_agent(session, identity)
    w = await make_world(session, identity)
    w.agent = agent
    identity.add_procurement("buyer.api2@company.com")
    number = await raise_sourcing_rt(api, w)
    vendor = await make_vendor(session, w.item, 1000)
    vendor.quote_email = f"q.{vendor.vendor_code.lower()}@vendor.example"
    # the fixture signs in ONE user at a time, so each client is made right before it is used
    r = await api("employee", user_id=w.employee).post(f"/tickets/{number}/sourcing/vendor-found", json={})
    assert r.status_code == 403
    r = await api("procurement").post(f"/tickets/{number}/sourcing/vendor-found",
                                      json={"vendor_code": vendor.vendor_code, "unit_price": "4500",
                                            "lead_time_days": 10})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "awaiting_procurement" and r.json()["sourcing"]["status"] == "quote_requested"

    # P2.5 option A: the vendor's quote is read and the assigned agent finalises it
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == number))
    text, facts = vendor_quote(4500)
    result = await reply(session, w, ticket, vendor, text)
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    await FIN.finalise(session, identity, agent, number, uuid.UUID(result["quote_id"]), None)

    employee = api("employee", user_id=w.employee)
    mine = next(t for t in (await employee.get("/my/tickets")).json()["tickets"] if t["ticket_number"] == number)
    assert mine["status"] == "awaiting_requester_confirmation" and mine["sourcing"]["total"] == "13500.00"
    assert "vendor_code" not in mine["sourcing"]
    r = await employee.post(f"/my/tickets/{number}/confirm-cost")
    assert r.status_code == 200 and r.json()["status"] == "awaiting_partner_approval"
    pending = (await api("partner", user_id=w.partner).get("/approvals")).json()["approvals"]
    mine = next(a for a in pending if a["ticket_number"] == number)
    assert mine["amount_basis"] == "final_quote" and mine["item_code"] is None


@pytest.mark.asyncio
async def test_wait_not_available_and_cancel_through_the_api(api, session, identity):  # noqa: F811
    w = await make_world(session, identity)
    identity.add_procurement("buyer.api3@company.com")
    first = await raise_sourcing_rt(api, w)
    buyer = api("procurement")
    r = await buyer.post(f"/tickets/{first}/sourcing/wait", json={"days": 7})
    assert r.status_code == 200 and r.json()["sourcing"]["wait_until"]
    r = await buyer.post(f"/tickets/{first}/sourcing/not-available", json={"reason": "Discontinued"})
    assert r.status_code == 200 and r.json()["status"] == "closed"

    second = await raise_sourcing_rt(api, w)
    assert (await api("employee", user_id=uuid.uuid4()).post(f"/my/tickets/{second}/cancel")).status_code == 404
    r = await api("employee", user_id=w.employee).post(f"/my/tickets/{second}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
