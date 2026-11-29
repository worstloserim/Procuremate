"""P4.1 routes: the FT payment panel, waive / deduct / withdraw / record / reverse, the Payments due list, the
payment_overdue flag and who may see what. Every test rolls back."""
from types import SimpleNamespace

import pytest
import pytest_asyncio

from app.api import mail as MAIL_API
from app.main import app
from tests.invoice_data import today
from tests.payment_data import ready_world
from tests.test_approval_api import api  # noqa: F401  (fixture)


@pytest_asyncio.fixture
async def world(session, identity, tmp_path, monkeypatch):
    async def no_background_read(email_id, request_id):
        return None
    app.dependency_overrides[MAIL_API.get_invoice_reader] = lambda: no_background_read
    w = await ready_world(session, identity, tmp_path, monkeypatch, late_days=4)
    # plain values: the API's own commits expire ORM objects of the shared test session
    return SimpleNamespace(ft=w.ft.ticket_number, rt=w.rt.ticket_number, agent=w.agent, employee=w.employee,
                           partner=w.partner)


@pytest.mark.asyncio
async def test_payment_panel_and_actions(api, session, identity, world):  # noqa: F811
    w = world
    agent = api("finance_support_agent", user_id=w.agent)
    fin = (await agent.get(f"/tickets/{w.ft}")).json()["finance"]
    assert fin["payment_state"] == "ready" and fin["payable"]["days_late"] == 4
    assert fin["payable"]["penalty"] == "3000.00" and fin["payable"]["net"] == "174000.00"
    assert fin["actions"] == {"waive": True, "deduct": True, "withdraw": True, "record": True, "reverse": False}
    other = (await api("finance_support_agent").get(f"/tickets/{w.ft}")).json()["finance"]
    assert not any(other["actions"].values())                          # only the assigned agent acts
    agent = api("finance_support_agent", user_id=w.agent)              # the fixture signs in the latest client
    r = await agent.post(f"/tickets/{w.ft}/payment/waive", json={"amount": "3000", "reason": "goodwill"})
    assert r.status_code == 200 and r.json()["net"] == "177000.00"
    r = await agent.post(f"/tickets/{w.ft}/payment/deductions", json={"amount": 1770, "reason": "TDS 1%"})
    assert r.status_code == 200 and r.json()["net"] == "175230.00"
    adj = r.json()["adjustment_id"]
    r = await agent.post(f"/tickets/{w.ft}/payment/adjustments/{adj}/withdraw", json={"reason": "TDS not due"})
    assert r.status_code == 200 and r.json()["net"] == "177000.00"
    # Payments due: open FTs ready for payment, soonest first
    due = (await agent.get("/tickets", params={"payments_due": "true"})).json()["tickets"]
    mine = next(t for t in due if t["ticket_number"] == w.ft)
    assert mine["net"] == "177000.00" and mine["payment_state"] == "ready" and mine["rt_ticket_number"] == w.rt
    assert [t["due_date"] for t in due] == sorted(t["due_date"] for t in due)
    body = {"paid_on": today().isoformat(), "amount_paid": "177000", "utr": "SBIN000123456"}
    bad = await agent.post(f"/tickets/{w.ft}/payment", json={**body, "utr": "12"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_utr"
    r = await agent.post(f"/tickets/{w.ft}/payment", json=body)
    assert r.status_code == 200 and r.json()["payment"]["utr"] == "SBIN000123456"
    again = await agent.post(f"/tickets/{w.ft}/payment", json=body)
    assert again.status_code == 409 and again.json()["code"] == "already_paid"
    fin = (await agent.get(f"/tickets/{w.ft}")).json()["finance"]
    assert fin["payment_state"] == "paid" and fin["actions"]["reverse"] is True and fin["actions"]["record"] is False
    assert w.ft not in [t["ticket_number"] for t in (await agent.get("/tickets", params={"payments_due": "true"}))
                        .json()["tickets"]]
    r = await agent.post(f"/tickets/{w.ft}/payment/reverse", json={"reason": "wrong amount"})
    assert r.status_code == 200 and r.json()["payment"]["status"] == "reversed"
    fin = (await agent.get(f"/tickets/{w.ft}")).json()["finance"]
    assert fin["payment"] is None and len(fin["earlier_payments"]) == 1 and fin["payment_state"] == "ready"


@pytest.mark.asyncio
async def test_no_payment_data_for_requester_partner_or_procurement(api, session, identity, world):  # noqa: F811
    w = world
    assert (await api("procurement").get(f"/tickets/{w.ft}")).status_code == 404
    assert (await api("procurement").get("/tickets", params={"payments_due": "true"})).json()["tickets"] == []
    assert (await api("procurement").post(f"/tickets/{w.ft}/payment", json={
        "paid_on": today().isoformat(), "amount_paid": "1", "utr": "UTR123456"})).status_code == 403
    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    rt = next(t for t in mine if t["ticket_number"] == w.rt)
    text = str(rt)
    assert "payable" not in text and "174000" not in text and "UTR" not in text and "penalty" not in text
    assert (await api("employee", user_id=w.employee).get(f"/tickets/{w.ft}")).status_code == 403
