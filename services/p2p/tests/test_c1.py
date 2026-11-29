"""C1 cleanup batch: the RFQ view is finance-agent only in the API (security fix), and no user-facing text says
FinanceFlow (ProcureMate is the product name; internal names stay)."""
import ast
import pathlib

import pytest

from tests.test_approval_api import api  # noqa: F401  (the api fixture)
from tests.test_sourcing import found, raise_sourcing, world  # noqa: F401  (the world fixture)


@pytest.mark.asyncio
async def test_procurement_never_gets_the_rfq_view_of_a_sourcing_rt(api, session, identity, world):  # noqa: F811
    w = world
    ticket, _ = await raise_sourcing(session, identity, w)
    await found(session, w, ticket, price="4500", identity=identity)       # RFQ to the one vendor (P2.5)
    number = ticket.ticket_number

    agent = (await api("finance_support_agent").get(f"/tickets/{number}")).json()
    assert agent["rfq"] is not None and agent["rfq"]["vendors_asked"] == 1      # finance agents see it

    buyer = await api("procurement").get(f"/tickets/{number}")
    assert buyer.status_code == 200
    detail = buyer.json()
    assert detail.get("sourcing")                                                # its own panel stays
    # finance-agent-only data: None or absent (no ratings, quote prices, PO, invoices, payments, history)
    for key in ("rfq", "po", "match", "finance", "delivery", "decisions", "context"):
        assert detail.get(key) is None, key


@pytest.mark.asyncio
async def test_an_employee_cannot_open_staff_ticket_detail(api, session, identity, world):  # noqa: F811
    ticket, _ = await raise_sourcing(session, identity, world)
    r = await api("employee", user_id=world.employee).get(f"/tickets/{ticket.ticket_number}")
    assert r.status_code == 403


# ---------------------------------------------------------------- product name in user-facing texts
APP = pathlib.Path(__file__).resolve().parents[1] / "app"


def _strings(tree: ast.AST) -> list[tuple[int, str]]:
    """String constants that are not docstrings (emails, notes, PDF text, error messages)."""
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and id(n) not in docs:
            value = n.value.decode("latin-1") if isinstance(n.value, bytes) else n.value
            if isinstance(value, str):
                out.append((n.lineno, value))
    return out


def test_no_user_facing_text_says_financeflow():
    found_lines = []
    for path in APP.rglob("*.py"):
        for no, value in _strings(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if "FinanceFlow" in value:
                found_lines.append(f"{path.name}:{no}")
    assert found_lines == []


# ---------------------------------------------------------------- Mail simulator: search and dismiss (C1)
async def _received(session, subject: str, ticket_id=None):
    import uuid as _uuid
    from app.models import EmailMessage
    email = EmailMessage(message_id=f"sim-{_uuid.uuid4()}", direction="in", mail_mode="simulator",
                         kind="delivery_invoice", ticket_id=ticket_id, from_address="billing@vendor.example",
                         to_addresses=["p2p@company.example"], subject=subject, body="Invoice attached",
                         status="received", flags={"unknown_reference": True})
    session.add(email)
    await session.flush()
    return email


@pytest.mark.asyncio
async def test_search_finds_the_subject_and_the_ticket_number(api, session, identity, world):  # noqa: F811
    ticket, _ = await raise_sourcing(session, identity, world)
    tag = ticket.ticket_number[-5:]
    await _received(session, f"Invoice for PO/2099-00/X{tag} please")
    linked = await _received(session, "No reference at all", ticket_id=ticket.id)
    client = api("finance_support_agent")
    by_subject = (await client.get(f"/mail/simulator/messages?q=PO/2099-00/X{tag}")).json()["messages"]
    assert [m["subject"] for m in by_subject] == [f"Invoice for PO/2099-00/X{tag} please"]
    by_ticket = (await client.get(f"/mail/simulator/messages?q={ticket.ticket_number.lower()}")).json()["messages"]
    assert str(linked.id) in {m["id"] for m in by_ticket}
    assert all(m["ticket_number"] == ticket.ticket_number or ticket.ticket_number in m["subject"] for m in by_ticket)
    assert (await client.get("/mail/simulator/messages?q=%25_nothing_%25zz")).json()["messages"] == []


@pytest.mark.asyncio
async def test_an_email_without_a_ticket_is_dismissed_with_a_reason(api, session, identity, world):  # noqa: F811
    from tests.purchase_data import events
    ticket, _ = await raise_sourcing(session, identity, world)
    lonely = await _received(session, "Invoice INV-77 / PO unknown")
    linked = await _received(session, "Invoice on a ticket", ticket_id=ticket.id)
    other = await _received(session, "Another lonely email")
    lonely_id, linked_id, other_id = str(lonely.id), str(linked.id), str(other.id)

    assert (await api("procurement").post(f"/mail/simulator/messages/{lonely_id}/dismiss",
                                          json={"reason": "spam"})).status_code == 403
    agent = api("finance_support_agent")
    r = await agent.post(f"/mail/simulator/messages/{lonely_id}/dismiss", json={"reason": "Not our vendor, call 9876543210"})
    assert r.status_code == 200 and r.json()["changed"] is True
    again = await agent.post(f"/mail/simulator/messages/{lonely_id}/dismiss", json={"reason": "again"})
    assert again.json()["changed"] is False                                       # a repeat changes nothing
    found_events = await events(session, "p2p.invoice_email_dismissed", email_id=lonely_id)
    assert len(found_events) == 1 and found_events[0]["scope"] == "no_ticket"
    assert "9876543210" not in found_events[0]["reason"]                           # masked
    view = {m["id"]: m for m in (await agent.get("/mail/simulator/messages?q=INV-77")).json()["messages"]}
    assert view[lonely_id]["dismissed"] is True and view[lonely_id]["can_dismiss"] is False
    # a refusal rolls the request back, so refusals are checked last
    assert (await agent.post(f"/mail/simulator/messages/{linked_id}/dismiss",
                             json={"reason": "x"})).status_code == 404            # ticket emails: on the ticket
    assert (await agent.post(f"/mail/simulator/messages/{other_id}/dismiss", json={"reason": " "})).status_code == 422
