"""P2.3 routes: POST /tickets/{n}/rfq/go-ahead | finalise | budget-recheck (assigned finance agent only), the
selection on the agent's RFQ panel, and the round-2 details in the partner's Approvals tab."""
import pytest

from app.models import Selection
from sqlalchemy import select
from tests.purchase_data import make_agent
from tests.test_approval_api import api  # noqa: F401  (fixture)
from tests.test_finalise import answer, build


@pytest.mark.asyncio
async def test_finalise_routes(api, session, identity, tmp_path, monkeypatch):  # noqa: F811
    w = await build(session, identity, tmp_path, monkeypatch)
    q = await answer(session, identity, w, w.vendors[0], 88001)         # +10.0012% -> round 2
    for v in w.vendors[1:]:
        await answer(session, identity, w, v)
    number, vendor_code = w.ticket.ticket_number, w.vendors[0].vendor_code   # a refused call rolls back (expires)

    detail = (await api("finance_support_agent", user_id=w.agent).get(f"/tickets/{number}")).json()["rfq"]
    assert detail["selection"]["status"] == "recommended" and detail["can_go_ahead"] is False
    assert detail["selection"]["candidates"][0]["vendor_code"] == vendor_code

    r = await api("finance_support_agent", user_id=w.agent).post(f"/tickets/{number}/rfq/go-ahead")
    assert r.status_code == 409 and r.json()["code"] in ("too_early", "already_recommended")
    r = await api("procurement").post(f"/tickets/{number}/rfq/finalise", json={"quote_id": str(q)})
    assert r.status_code == 403
    other = await make_agent(session, identity)
    r = await api("finance_support_agent", user_id=other).post(f"/tickets/{number}/rfq/finalise",
                                                               json={"quote_id": str(q)})
    assert r.status_code == 403 and r.json()["code"] == "not_assigned_agent"

    r = await api("finance_support_agent", user_id=w.agent).post(f"/tickets/{number}/rfq/finalise",
                                                                 json={"quote_id": str(q)})
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "awaiting_reapproval" and r.json()["ticket_status"] == "awaiting_partner_approval"

    tab = (await api("employee", "partner", user_id=w.partner).get("/approvals")).json()["approvals"]
    mine = next(a for a in tab if a["ticket_number"] == number)
    assert mine["round"] == 2 and mine["amount_basis"] == "final_quote"
    assert mine["round2"]["amount_excl_gst"] == "176002.00" and mine["round2"]["followed_recommendation"] is True

    r = await api("employee", "partner", user_id=w.partner).post(f"/approvals/{number}/approve")
    assert r.status_code == 200 and r.json()["ticket_status"] == "in_progress"
    assert (await session.scalar(select(Selection).where(Selection.rfq_id == w.rfq.id))).status == "ready_for_po"

    r = await api("finance_support_agent", user_id=w.agent).post(f"/tickets/{number}/rfq/budget-recheck")
    assert r.status_code == 409 and r.json()["code"] == "not_on_hold"
    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    text = str(next(t for t in mine if t["ticket_number"] == number))
    assert "176002" not in text and vendor_code not in text
