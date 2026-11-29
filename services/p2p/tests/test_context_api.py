"""P4.2 routes: GET /tickets/{number} carries "context" and "decisions" for finance agents only. Procurement, the
requester (/my/tickets) and the partner (/approvals) get none of it. Every test rolls back."""
from types import SimpleNamespace

import pytest
import pytest_asyncio

from app.api import mail as MAIL_API
from app.main import app
from tests.payment_data import pay, ready_world
from tests.purchase_data import make_agent, make_world, only_these_agents
from tests.test_approval_api import api  # noqa: F401  (fixture)
from tests.test_sourcing_api import raise_sourcing_rt

NEW_KEYS = ("context", "decisions")


@pytest_asyncio.fixture
async def world(session, identity, tmp_path, monkeypatch):
    async def no_background_read(email_id, request_id):
        return None
    app.dependency_overrides[MAIL_API.get_invoice_reader] = lambda: no_background_read
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w)
    return SimpleNamespace(ft=w.ft.ticket_number, rt=w.rt.ticket_number, agent=w.agent, employee=w.employee,
                           partner=w.partner, vendor=w.vendor.vendor_code)


@pytest.mark.asyncio
async def test_finance_agent_sees_vendor_history_last_price_and_decisions(api, session, identity, world):  # noqa: F811
    w = world
    detail = (await api("finance_support_agent").get(f"/tickets/{w.rt}")).json()
    assert detail["context"]["vendors"][w.vendor]["paid_orders"] == 1
    assert detail["context"]["last_paid"][0]["unit_price"] == "75000.00"
    assert detail["context"]["vendor_warning"] is None
    kinds = {d["kind"] for d in detail["decisions"]}
    assert {"payment_recorded", "partner_decision", "quote_finalised", "match_result"} <= kinds
    assert all("@" not in str(d) for d in detail["decisions"])              # no email addresses
    ft = (await api("finance_support_agent").get(f"/tickets/{w.ft}")).json()
    assert ft["context"] is None and {d["kind"] for d in ft["decisions"]} == kinds


@pytest.mark.asyncio
async def test_requester_and_partner_get_none_of_it(api, session, identity, world):  # noqa: F811
    w = world
    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    assert any(t["ticket_number"] == w.rt for t in mine)
    for t in mine:
        assert not any(k in t for k in NEW_KEYS)
    assert (await api("employee", user_id=w.employee).get(f"/tickets/{w.rt}")).status_code == 403
    decided = (await api("employee", "partner", user_id=w.partner).get("/approvals",
                                                                       params={"state": "decided"})).json()
    assert not any(k in str(decided) for k in ('"decisions"', "vendor_warning", "last_paid"))


@pytest.mark.asyncio
async def test_procurement_gets_no_context_on_a_sourcing_rt(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    identity.add_procurement("buyer.context@company.com")
    number = await raise_sourcing_rt(api, w)
    detail = (await api("procurement").get(f"/tickets/{number}")).json()
    assert detail["context"] is None and detail["decisions"] is None
    agent = (await api("finance_support_agent").get(f"/tickets/{number}")).json()
    assert agent["context"]["last_paid"] == [] and isinstance(agent["decisions"], list)   # not in the catalogue
