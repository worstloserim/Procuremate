"""P2.1 routes: the partner approves in the Approvals tab -> RFQ out; the agent's ticket view has the RFQ panel;
the requester sees only the one customer note (no vendors, no RFQ data)."""
import pytest

from tests.purchase_data import make_agent, make_world, only_these_agents
from tests.test_approval_api import api  # noqa: F401  (fixture)
from tests.test_purchase_api import raise_rt
from tests.test_rfq import give_emails, only_these_reminders


@pytest.mark.asyncio
async def test_approve_sends_rfq_and_the_agent_sees_the_panel(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await only_these_reminders(session)
    agent_id = await make_agent(session, identity)
    w = await make_world(session, identity, prices=(72000, 80000))      # the test laptop has 2 vendors
    vendors = await give_emails(session, w.item)
    ticket = (await raise_rt(api, w))["ticket_number"]

    r = await api("employee", "partner", user_id=w.partner).post(f"/approvals/{ticket}/approve")
    assert r.status_code == 200 and r.json()["ticket_status"] == "in_progress"

    detail = (await api("finance_support_agent", user_id=agent_id).get(f"/tickets/{ticket}")).json()
    panel = detail["rfq"]
    assert panel["vendors_asked"] == 2 and panel["min_quotes"] == 3 and panel["below_minimum"] is True
    assert [v["vendor_code"] for v in panel["vendors"]] == [v.vendor_code for v in vendors]
    assert all(v["status"] == "sent" and v["sent_at"] and v["due_at"] for v in panel["vendors"])
    assert "@" not in str(panel)
    assert detail["next_due_reminder"] is not None                      # the 18-hour vendor reminder

    mail = (await api("finance_support_agent").get("/mail/simulator/messages?limit=200")).json()["messages"]
    mine = [m for m in mail if m["ticket_number"] == ticket]
    assert sorted(m["kind"] for m in mine) == ["approval_request", "rfq", "rfq", "rfq_agent_alert"]

    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    t = next(t for t in mine if t["ticket_number"] == ticket)
    assert "rfq" not in t
    assert t["customer_notes"][-1]["body"].endswith("; we have asked vendors for quotes.")
    assert not any(v.vendor_code in str(t) for v in vendors)
