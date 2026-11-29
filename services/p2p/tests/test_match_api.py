"""P3.2 routes: the Match panel, FT and EX tickets in P2P tickets (type filter, number search), the EX actions,
Set aside and Dismiss, and the requester's plain words on My requests. Every test rolls back."""
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.api import mail as MAIL_API
from app.main import app
from app.models import EmailMessage, ExceptionCase, Ticket
from tests.invoice_data import invoice_world, read, send, ticket_of
from tests.match_data import cases, child, confirm, facts_for, invoice, text_for
from tests.test_approval_api import api  # noqa: F401  (fixture)


@pytest_asyncio.fixture
async def world(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)

    async def no_background_read(email_id, request_id):
        return None
    app.dependency_overrides[MAIL_API.get_invoice_reader] = lambda: no_background_read
    return w


async def mismatch(session, identity, w):
    await invoice(session, identity, w, unit=70000)
    await confirm(session, identity, w)
    [ex] = await cases(session, w)
    return await session.get(Ticket, ex.ex_ticket_id)


@pytest.mark.asyncio
async def test_match_panel_ft_and_ex_views(api, session, identity, world):  # noqa: F811
    w = world
    ex_ticket = await mismatch(session, identity, w)
    rt = await ticket_of(session, w)
    ft = await child(session, rt, "finance_tracking")
    # plain values: the API's own commits expire ORM objects of the shared test session
    from types import SimpleNamespace
    rt, ft, ex_ticket = (SimpleNamespace(ticket_number=t.ticket_number) for t in (rt, ft, ex_ticket))

    def agent():
        return api("finance_support_agent", user_id=w.agent)
    detail = (await agent().get(f"/tickets/{rt.ticket_number}")).json()
    match = detail["match"]
    assert match["latest"]["passed"] is False and match["ft_ticket_number"] == ft.ticket_number
    assert match["open_exception"] == {"ticket_number": ex_ticket.ticket_number, "kind": "mismatch"}
    red = [(row["field"], row["po"], row["invoice"]) for row in match["latest"]["rows"] if not row["ok"]]
    assert red == [("unit_price", "75000", "70000"), ("grand_total", "177000", "165200")]
    assert {(l["ticket_number"], l["link_type"]) for l in detail["links"]} == {(ft.ticket_number, "finance_tracking")}
    ex = (await agent().get(f"/tickets/{ex_ticket.ticket_number.lower()}")).json()
    assert ex["ticket_type"] == "exception" and ex["exception"]["kind"] == "mismatch"
    # the EX names both its FT and its request (the chips show plain labels from these types)
    assert {(l["ticket_number"], l["ticket_type"]) for l in ex["links"]} == {
        (ft.ticket_number, "finance_tracking"), (rt.ticket_number, "rt")}
    ft_links = (await agent().get(f"/tickets/{ft.ticket_number}")).json()["links"]
    assert {(l["ticket_number"], l["ticket_type"]) for l in ft_links} == {
        (rt.ticket_number, "rt"), (ex_ticket.ticket_number, "exception")}
    assert ex["exception"]["actions"]["resolve"] and not ex["exception"]["actions"]["record_return"]
    assert ex["exception"]["emails"][0]["kind"] == "ex_mismatch" and "@" not in str(ex["exception"]["emails"])
    fin = (await agent().get(f"/tickets/{ft.ticket_number}")).json()["finance"]
    assert fin["rt_ticket_number"] == rt.ticket_number and fin["match_passed"] is False
    assert fin["exceptions"][0]["ticket_number"] == ex_ticket.ticket_number
    # list: type filter and number search (also a pasted link)
    listed = (await agent().get("/tickets", params={"type": "exception"})).json()["tickets"]
    assert ex_ticket.ticket_number in [t["ticket_number"] for t in listed]
    found = (await agent().get("/tickets", params={"number": f"http://localhost:8080/#/p2p-tickets/"
                                                             f"{ft.ticket_number}"})).json()["tickets"]
    assert [t["ticket_number"] for t in found] == [ft.ticket_number]
    flags = next(t for t in listed if t["ticket_number"] == ex_ticket.ticket_number)["attention"]
    assert flags == ["exception_open"]
    other = api("finance_support_agent")
    assert (await other.get(f"/tickets/{ex_ticket.ticket_number}")).json()["exception"]["actions"]["resolve"] is False
    # procurement and the requester never see FT / EX tickets
    assert (await api("procurement").get(f"/tickets/{ex_ticket.ticket_number}")).status_code == 404
    assert (await api("procurement").get(f"/tickets/{ft.ticket_number}")).status_code == 404
    mine = (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
    assert [t["ticket_number"] for t in mine if t["ticket_number"] == rt.ticket_number] == [rt.ticket_number]
    assert all(not t["ticket_number"].startswith(("FT", "EX")) for t in mine)
    plain = next(t for t in mine if t["ticket_number"] == rt.ticket_number)
    assert plain["delivery"]["match_state"] == "vendor_correcting" and "70000" not in str(plain)
    # EX and FT are internal: work notes only
    r = await agent().post(f"/tickets/{ex_ticket.ticket_number}/notes", json={"note_type": "work", "body": "called"})
    assert r.status_code == 201
    # refusals last (a refused request rolls back the shared test session)
    r = await agent().post(f"/tickets/{ex_ticket.ticket_number}/notes", json={"note_type": "customer", "body": "hi"})
    assert r.status_code == 422
    r = await api("finance_support_agent").post(f"/tickets/{ex_ticket.ticket_number}/exception/resolve",
                                                json={"reason": "credit note"})
    assert r.status_code in (403, 404)                       # not the assigned agent


@pytest.mark.asyncio
async def test_exception_actions_through_the_api(api, session, identity, world):  # noqa: F811
    w = world
    await invoice(session, identity, w)
    await confirm(session, identity, w, "damaged")
    [ex] = await cases(session, w)
    n = (await session.get(Ticket, ex.ex_ticket_id)).ticket_number

    def agent():
        return api("finance_support_agent", user_id=w.agent)
    from tests.invoice_data import today
    r = await agent().post(f"/tickets/{n}/exception/return", json={"returned_on": today().isoformat(),
                                                                   "note": "courier"})
    assert r.status_code == 200, r.text
    r = await agent().post(f"/tickets/{n}/exception/rest-coming")
    assert r.status_code == 409 and r.json()["code"] == "wrong_exception_kind"
    r = await agent().post(f"/tickets/{n}/exception/email-vendor")
    assert r.status_code == 200
    r = await agent().post(f"/tickets/{n}/exception/delivered", json={"reason": "swapped at reception"})
    assert r.status_code == 200 and r.json()["round"] == 2
    mine = next(t for t in (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
                if t["ticket_number"] == w.ticket.ticket_number)
    assert mine["delivery"]["awaiting_confirmation"] and mine["delivery"]["round"] == 2
    r = await api("employee", user_id=w.employee).post(f"/my/tickets/{w.ticket.ticket_number}/delivery",
                                                       json={"outcome": "received_ok"})
    assert r.status_code == 200, r.text
    assert (await ticket_of(session, w)).status == "closed"
    r = await agent().post(f"/tickets/{n}/exception/resolve", json={"reason": "x"})
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_set_aside_and_dismiss_through_the_api(api, session, identity, world):  # noqa: F811
    w = world
    await invoice(session, identity, w)
    await invoice(session, identity, w, number="INV-0043")
    # an email with a wrong PO reference on this ticket
    await send(session, identity, w, text_for(w, number="INV-0044"), reference=f"PO/0000 / {w.ticket.ticket_number}")
    await confirm(session, identity, w)
    n = w.ticket.ticket_number
    agent_id = w.agent

    def agent():
        return api("finance_support_agent", user_id=agent_id)
    panel =(await agent().get(f"/tickets/{n}")).json()["delivery"]
    second = next(i for i in panel["invoices"] if i["can_set_aside"])
    wrong = next(e for e in panel["other_emails"] if e["kind"] == "unmatched")
    assert "invoice_needs_review" in (await agent().get("/tickets", params={"number": n})).json()["tickets"][0][
        "attention"]
    r = await agent().post(f"/tickets/{n}/emails/{wrong['email_id']}/dismiss", json={"reason": "vendor resent it"})
    assert r.status_code == 200 and r.json()["changed"] is True
    email = await session.scalar(select(EmailMessage).where(EmailMessage.id == __import__("uuid").UUID(
        wrong["email_id"])).execution_options(populate_existing=True))
    assert email.dismiss_reason == "vendor resent it"
    r = await agent().post(f"/tickets/{n}/invoices/{second['invoice_id']}/set-aside", json={"reason": ""})
    assert r.status_code == 422
    r = await agent().post(f"/tickets/{n}/invoices/{second['invoice_id']}/set-aside",
                           json={"reason": "duplicate copy from the vendor"})
    assert r.status_code == 200 and r.json()["match"] == {"passed": True}
    detail = (await agent().get("/tickets", params={"number": n})).json()["tickets"][0]
    assert detail["status"] == "closed" and detail["attention"] == []
    r = await agent().post(f"/tickets/{n}/invoices/{second['invoice_id']}/fields/invoice_number",
                           json={"value": "INV-0045", "reason": "x"})
    assert r.status_code == 409                                     # closed ticket / set-aside invoice: records only
