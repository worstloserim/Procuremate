"""P2.2 routes: POST /mail/simulator/vendor-replies (finance agents and procurement), the quote on the agent's RFQ
panel, POST /tickets/{n}/quotes/{id}/fields/{field} and /complete, GET /tickets/{n}/attachments/{id}."""
import pytest
import pytest_asyncio

from app.api import mail as MAIL_API
from app.api import tickets as TICKETS_API
from app.main import app
from app.filestore.object_store import LocalFolderStore
from app.supervisor import quotes as Q
from tests.purchase_data import make_agent, make_world, only_these_agents
from tests.quote_data import COMPLETE, MISSING, FakeChat, complete_text, make_pdf, missing_text, read_all
from tests.test_approval_api import api  # noqa: F401  (fixture)
from tests.test_rfq import give_emails, only_these_reminders, raise_and_approve


@pytest_asyncio.fixture
async def world(session, identity, tmp_path, monkeypatch):
    store = LocalFolderStore(tmp_path)
    monkeypatch.setattr(Q, "get_store", lambda: store)
    monkeypatch.setattr(TICKETS_API, "get_store", lambda: store)
    kicked = []

    async def no_background_read(email_id, request_id):   # test data is in a rolled-back transaction
        kicked.append(email_id)
    app.dependency_overrides[MAIL_API.get_quote_reader] = lambda: no_background_read
    await only_these_agents(session)
    await only_these_reminders(session)
    w = await make_world(session, identity)
    w.agent = await make_agent(session, identity)
    w.vendors = await give_emails(session, w.item)
    w.ticket, w.rfq = await raise_and_approve(session, identity, w)
    w.kicked = kicked
    return w


def form(w, vendor, text, **extra):
    return {"reference": f"{w.ticket.ticket_number} / {vendor.vendor_code}", "from_address": vendor.quote_email,
            "text": text, **extra}


@pytest.mark.asyncio
async def test_agent_and_procurement_add_replies_others_cannot(api, session, identity, world):  # noqa: F811
    w, v = world, world.vendors[0]
    ref = f"{w.ticket.ticket_number} / {v.vendor_code}"
    r = await api("finance_support_agent", user_id=w.agent).post("/mail/simulator/vendor-replies",
                                                                  data=form(w, v, complete_text(ref)))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] and body["quote_status"] == "reading" and len(w.kicked) == 1   # background try asked
    v2 = w.vendors[1]
    r = await api("procurement").post("/mail/simulator/vendor-replies",
                                      data=form(w, v2, missing_text(f"{w.ticket.ticket_number} / {v2.vendor_code}")))
    assert r.status_code == 201
    for roles in (("data_admin",), ("employee",), ("auditor",), ("finance_admin",)):
        r = await api(*roles).post("/mail/simulator/vendor-replies", data=form(w, v, "x"))
        assert r.status_code == 403, roles

    inbox = (await api("finance_support_agent").get("/mail/simulator/messages?limit=200")).json()["messages"]
    inbound = [m for m in inbox if m["direction"] == "in" and m["ticket_number"] == w.ticket.ticket_number]
    assert len(inbound) == 2 and {m["kind"] for m in inbound} == {"vendor_reply"}


@pytest.mark.asyncio
async def test_refusals_answer_clearly_and_are_kept(api, session, identity, world):  # noqa: F811
    w, v = world, world.vendors[0]
    client = api("finance_support_agent", user_id=w.agent)
    r = await client.post("/mail/simulator/vendor-replies", data=form(w, v, "x", reference="hello"))
    assert r.status_code == 422 and r.json()["code"] == "reference_not_found"
    r = await client.post("/mail/simulator/vendor-replies", data=form(w, v, "x", from_address="a@elsewhere.example"))
    assert r.status_code == 422 and r.json()["code"] == "sender_not_registered"
    assert "registered quote email" in r.json()["message"]
    r = await client.post("/mail/simulator/vendor-replies", data=form(w, v, ""),
                          files={"pdf": ("quote.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 422 and r.json()["code"] == "not_pdf"


@pytest.mark.asyncio
async def test_agent_sees_the_quote_corrects_it_and_downloads_the_pdf(api, session, identity, world):  # noqa: F811
    w, v = world, world.vendors[0]
    ref = f"{w.ticket.ticket_number} / {v.vendor_code}"
    pdf = make_pdf(["Unit price Rs. 78,000", "GST 18%"])
    r = await api("finance_support_agent", user_id=w.agent).post(
        "/mail/simulator/vendor-replies", data=form(w, v, missing_text(ref)),
        files={"pdf": ("my quote.pdf", pdf, "application/pdf")})
    assert r.status_code == 201
    quote_id, attachment_id = r.json()["quote_id"], r.json()["attachments"][0]["id"]
    await read_all(session, identity, FakeChat(MISSING))          # what the P2P worker does

    agent = api("finance_support_agent", user_id=w.agent)
    panel = (await agent.get(f"/tickets/{w.ticket.ticket_number}")).json()["rfq"]
    row = next(x for x in panel["vendors"] if x["vendor_code"] == v.vendor_code)
    assert row["status"] == "replied" and panel["received"] == 1
    quote = row["quote"]
    assert quote["status"] == "incomplete" and quote["missing_asked_at"]
    by_field = {f["field"]: f for f in quote["fields"]}
    assert by_field["unit_price"]["value"] == "78000" and by_field["total"]["check"] == "missing"
    assert quote["attachments"][0]["stored"] is True and "extracted_text" not in quote["attachments"][0]
    assert "@" not in str(panel)

    path = f"/tickets/{w.ticket.ticket_number}/quotes/{quote_id}"
    r = await agent.post(f"{path}/fields/total", json={"value": "184080", "reason": "vendor phoned"})
    assert r.status_code == 200 and r.json()["value"] == "184080"
    r = await agent.post(f"{path}/fields/total", json={"value": "abc", "reason": "x"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_value"
    r = await agent.post(f"{path}/complete", json={})
    assert r.status_code == 409 and r.json()["code"] == "fields_missing"
    for field, value in (("delivery_days", "7"), ("payment_terms", "30 days")):
        assert (await agent.post(f"{path}/fields/{field}", json={"value": value, "reason": "phone"})).status_code == 200
    detail = (await agent.get(f"/tickets/{w.ticket.ticket_number}")).json()
    row = next(x for x in detail["rfq"]["vendors"] if x["vendor_code"] == v.vendor_code)
    assert row["quote"]["status"] == "complete"

    r = await agent.get(f"/tickets/{w.ticket.ticket_number}/attachments/{attachment_id}")
    assert r.status_code == 200 and r.content == pdf
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("attachment;")          # never inline
    assert "my quote" not in r.headers["content-disposition"]                 # our own file name
    assert r.headers["x-content-type-options"] == "nosniff"

    # procurement cannot see a catalogue RT, so neither the ticket nor its file (404); requesters never
    assert (await api("procurement").get(f"/tickets/{w.ticket.ticket_number}/attachments/{attachment_id}")
            ).status_code == 404
    assert (await api("employee").get(f"/tickets/{w.ticket.ticket_number}/attachments/{attachment_id}")
            ).status_code == 403
    assert (await api("procurement").post(f"{path}/complete", json={})).status_code == 403


@pytest.mark.asyncio
async def test_requester_gets_one_note_and_no_quote_data(api, session, identity, world):  # noqa: F811
    w = world
    for v in w.vendors[:2]:
        await Q.receive_reply(session, user_id=w.agent, reference=f"{w.ticket.ticket_number} / {v.vendor_code}",
                              from_address=v.quote_email, text=complete_text(f"{w.ticket.ticket_number}"), pdf=None,
                              request_id=f"req-{v.vendor_code}")
    await read_all(session, identity, FakeChat(COMPLETE))
    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    t = next(t for t in mine if t["ticket_number"] == w.ticket.ticket_number)
    notes = [n["body"] for n in t["customer_notes"]]
    assert sum(n.startswith("Quotes from vendors are coming in") for n in notes) == 1
    text = str(t)
    assert "188800" not in text and not any(v.vendor_code in text or v.name in text for v in w.vendors)
