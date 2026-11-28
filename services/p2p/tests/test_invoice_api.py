"""P3.1 routes: the Mail simulator "Delivery and invoice" email, the agent's panel and actions, the invoice PDF
download, and the requester's answer on My requests. Every test rolls back."""
import pytest
import pytest_asyncio

from app.api import mail as MAIL_API
from app.api import tickets as TICKETS_API
from app.main import app
from tests.invoice_data import facts, invoice_text, invoice_world, read, ticket_of
from tests.quote_data import make_pdf
from tests.test_approval_api import api  # noqa: F401  (fixture)


@pytest_asyncio.fixture
async def world(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    monkeypatch.setattr(TICKETS_API, "get_store", lambda: w.store)
    kicked = []

    async def no_background_read(email_id, request_id):   # test data is in a rolled-back transaction
        kicked.append(email_id)
    app.dependency_overrides[MAIL_API.get_invoice_reader] = lambda: no_background_read
    w.kicked = kicked
    return w


def form(w, text, **extra):
    return {"reference": f"{w.po.po_number} / {w.ticket.ticket_number}", "from_address": w.vendor.quote_email,
            "text": text, "kind": "delivery_invoice", **extra}


@pytest.mark.asyncio
async def test_mail_simulator_sends_a_delivery_invoice_email(api, session, identity, world):  # noqa: F811
    w = world
    pdf = make_pdf(["Tax invoice no: INV-0042", "A/C No: 50100123456789"])
    r = await api("finance_support_agent", user_id=w.agent).post(
        "/mail/simulator/vendor-replies", data=form(w, invoice_text(w)),
        files={"pdf": ("invoice.pdf", pdf, "application/pdf")})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "delivery_invoice" and body["invoice_status"] == "reading" and len(w.kicked) == 1
    assert body["po_number"] == w.po.po_number and "bank_details_sent" in body["flags"]
    r = await api("procurement").post("/mail/simulator/vendor-replies",
                                      data=form(w, invoice_text(w, number="INV-0043")))
    assert r.status_code == 201
    for roles in (("employee",), ("data_admin",), ("auditor",)):
        r = await api(*roles).post("/mail/simulator/vendor-replies", data=form(w, "x"))
        assert r.status_code == 403, roles
    # without kind, a PO reference still means the delivery-date reply (P2.5 unchanged)
    r = await api("finance_support_agent", user_id=w.agent).post(
        "/mail/simulator/vendor-replies", data={k: v for k, v in form(w, "Delivery on 5 Dec.").items() if k != "kind"})
    assert r.status_code == 201 and r.json()["kind"] == "po_reply"
    r = await api("finance_support_agent", user_id=w.agent).post(
        "/mail/simulator/vendor-replies", data=form(w, "x", kind="other"))
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_agent_panel_download_and_actions(api, session, identity, world):  # noqa: F811
    w = world
    pdf = make_pdf(["Tax invoice no: INV-0042"])
    r = await api("finance_support_agent", user_id=w.agent).post(
        "/mail/simulator/vendor-replies", data=form(w, invoice_text(w)),
        files={"pdf": ("vendor name.pdf", pdf, "application/pdf")})
    await read(session, identity, facts(w, grand_total="177100.00"))      # not written by the vendor -> review
    n = w.ticket.ticket_number

    def agent():          # api() signs in one user for the whole app: make the client right before each call
        return api("finance_support_agent", user_id=w.agent)
    detail = (await agent().get(f"/tickets/{n}")).json()
    panel = detail["delivery"]
    [inv] = panel["invoices"]
    assert inv["status"] == "needs_review" and panel["awaiting_confirmation"] and panel["can_record"]
    assert inv["due_date"] and panel["next_reminder"] and inv["attachments"][0]["stored"]
    grand = next(f for f in inv["fields"] if f["field"] == "grand_total")
    assert grand["check"] == "needs_review" and grand["reason"] == "this value is not in the vendor's text"
    listed = (await agent().get(f"/tickets?number={n}")).json()["tickets"][0]
    assert "invoice_needs_review" in listed["attention"]

    r = await agent().get(f"/tickets/{n}/invoices/{inv['invoice_id']}/pdf")
    assert r.status_code == 200 and r.content == pdf
    assert r.headers["content-disposition"] == f'attachment; filename="{n}-invoice-{inv["invoice_id"][:8]}.pdf"'
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    r = await api("procurement").get(f"/tickets/{n}/invoices/{inv['invoice_id']}/pdf")
    assert r.status_code == 403                                           # finance agents only
    r = await api("employee", user_id=w.employee).get(f"/tickets/{n}/invoices/{inv['invoice_id']}/pdf")
    assert r.status_code == 403

    r = await agent().post(f"/tickets/{n}/invoices/{inv['invoice_id']}/fields/grand_total",
                           json={"value": "177000", "reason": "the PDF says 1,77,000"})
    assert r.status_code == 200 and r.json()["status"] == "complete", r.text
    r = await agent().post(f"/tickets/{n}/invoices/{inv['invoice_id']}/fields/vendor_gstin",
                           json={"value": "not-a-gstin", "reason": "x"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_value"
    r = await agent().post(f"/tickets/{n}/invoices/{inv['invoice_id']}/reviewed", json={})
    assert r.status_code == 200
    r = await api("finance_support_agent").post(f"/tickets/{n}/delivery/record",
                                                json={"outcome": "received_ok", "reason": "phone"})
    assert r.status_code == 403 and r.json()["code"] == "not_assigned_agent"
    r = await agent().post(f"/tickets/{n}/delivery/record", json={"outcome": "received_ok"})
    assert r.status_code == 422                                           # a reason is required
    r = await agent().post(f"/tickets/{n}/delivery/record", json={"outcome": "received_ok",
                                                                   "reason": "confirmed by phone"})
    assert r.status_code == 200 and r.json()["confirmation"]["recorded_by_type"] == "agent"
    panel = (await agent().get(f"/tickets/{n}")).json()["delivery"]
    assert panel["confirmation"]["outcome"] == "received_ok" and not panel["can_record"]
    assert (await api("procurement").get(f"/tickets/{n}")).status_code == 404   # not a sourcing ticket


@pytest.mark.asyncio
async def test_requester_answers_on_my_requests(api, session, identity, world):  # noqa: F811
    w = world
    await api("finance_support_agent", user_id=w.agent).post("/mail/simulator/vendor-replies",
                                                              data=form(w, invoice_text(w)))
    await read(session, identity, facts(w))
    n = w.ticket.ticket_number

    def me():             # api() signs in one user for the whole app: make the client right before each call
        return api("employee", user_id=w.employee)
    mine = (await me().get(f"/my/tickets?number={n}")).json()["tickets"][0]
    assert mine["status"] == "pending" and mine["delivery"]["awaiting_confirmation"]
    assert "177000" not in str(mine) and w.vendor.name not in str(mine)
    r = await api("employee", user_id=w.manager).post(f"/my/tickets/{n}/delivery", json={"outcome": "received_ok"})
    assert r.status_code == 404                                           # not the manager
    r = await api("employee", "partner", user_id=w.partner).post(f"/my/tickets/{n}/delivery",
                                                                 json={"outcome": "received_ok"})
    assert r.status_code == 404                                           # not the partner
    r = await me().post(f"/my/tickets/{n}/delivery", json={"outcome": "damaged"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_fields"
    r = await me().post(f"/my/tickets/{n}/delivery", json={"outcome": "lost"})
    assert r.status_code == 422
    r = await me().post(f"/my/tickets/{n}/delivery", json={"outcome": "short_quantity", "quantity_received": "1",
                                                           "description": "one box missing"})
    assert r.status_code == 200, r.text
    r = await me().post(f"/my/tickets/{n}/delivery", json={"outcome": "received_ok"})
    assert r.status_code == 409 and r.json()["code"] == "already_confirmed"
    mine = (await me().get(f"/my/tickets?number={n}")).json()["tickets"][0]
    assert mine["delivery"]["answer"] == "short_quantity" and not mine["delivery"]["awaiting_confirmation"]
    assert (await ticket_of(session, w)).status == "pending"
