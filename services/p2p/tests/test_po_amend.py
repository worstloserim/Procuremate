"""C3: PO versions (owner decisions 29 Nov). Supervisor called directly with the test session and a fake Identity;
every test rolls back. World (test_po_replies.po_world): one PO for 2 units at Rs 75,000 + 18% GST
(Rs 1,50,000 excl. GST), raised today; Deliver by = PO date + 7 days."""
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.filestore.object_store import LocalFolderStore
from app.models import (Budget, DecisionTrace, DeliveryConfirmation, DeliveryRound, PoLine, PoVersion, PurchaseOrder,
                        Reminder, Ticket)
from app.supervisor import po_amend as AMEND
from app.supervisor import po_replies as R
from app.tools.errors import PurchaseError
from tests.invoice_data import invoice_world, today
from tests.match_data import child, confirm, invoice, results
from tests.payment_data import pay
from tests.purchase_data import events
from tests.test_approval_api import api  # noqa: F401  (the api fixture)
from tests.test_po_replies import po_world
from tests.test_rfq import mails, notes


async def world(session, identity, tmp_path, monkeypatch, *, with_invoices: bool = False):
    w = await (invoice_world if with_invoices else po_world)(session, identity, tmp_path, monkeypatch)
    w.store = LocalFolderStore(tmp_path)
    monkeypatch.setattr(AMEND, "get_store", lambda: w.store)
    return w


async def amend(session, identity, w, *, request_id=None, **body):
    body.setdefault("reason", "Vendor asked for it by phone")
    return await AMEND.amend(session, identity, w.agent, w.ticket.ticket_number, body,
                             request_id=request_id or f"amend-{uuid.uuid4()}")


async def refused(call) -> PurchaseError:
    with pytest.raises(PurchaseError) as error:
        await call
    return error.value


async def budget(session, w) -> Budget:
    return await session.scalar(select(Budget).where(Budget.project_id == w.po.project_id)
                                .execution_options(populate_existing=True))


async def po_of(session, w) -> PurchaseOrder:
    return await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == w.po.id)
                                .execution_options(populate_existing=True))


async def due_po_timers(session, w) -> list[Reminder]:
    return list((await session.scalars(select(Reminder).where(Reminder.po_id == w.po.id, Reminder.status == "due")
                                       .order_by(Reminder.kind))).all())


# ---------------------------------------------------------------- quantity down
@pytest.mark.asyncio
async def test_quantity_down_moves_committed_and_keeps_rev_0(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    committed = (await budget(session, w)).committed
    old_sha = w.po.pdf_sha256
    out = await amend(session, identity, w, quantity="1")
    assert out["revision"] == 1 and out["amount_excl_gst"] == "75000.00"
    po = await po_of(session, w)
    line = await session.scalar(select(PoLine).where(PoLine.po_id == po.id))
    assert (line.quantity, line.amount_excl_gst, line.total_incl_gst) == (Decimal("1.000"), Decimal("75000.00"),
                                                                           Decimal("88500.00"))
    assert (po.amount_excl_gst, po.total_incl_gst, po.revision) == (Decimal("75000.00"), Decimal("88500.00"), 1)
    assert (await budget(session, w)).committed == committed - Decimal("75000.00")       # the only stored copy
    versions = (await session.scalars(select(PoVersion).where(PoVersion.po_id == po.id)
                                      .order_by(PoVersion.revision))).all()
    assert [v.revision for v in versions] == [0, 1]
    assert versions[0].snapshot["lines"][0]["quantity"] == "2.000" and versions[0].pdf_sha256 == old_sha
    assert versions[1].changes == [{"field": "quantity", "old": "2.000", "new": "1.000"}]
    # both PDFs stay downloadable; the new one says Rev 1
    key0, name0 = await AMEND.version_pdf(session, po, 0)
    key1, name1 = await AMEND.version_pdf(session, po, 1)
    assert key0 != key1 and name1.endswith("-Rev1.pdf") and not name0.endswith("Rev0.pdf")
    assert b"Rev 1" in await w.store.get(key1)
    sent = await mails(session, w.ticket, "po_amended")
    assert len(sent) == 1 and sent[0].to_addresses == [w.vendor.quote_email]
    assert sent[0].subject == f"{po.po_number} / {w.ticket.ticket_number} (amended, Rev 1)"
    assert (await notes(session, w.ticket, "customer"))[-1].body == (
        f"The purchase order for your request {w.ticket.ticket_number} was amended: the quantity is now 1 "
        f"{line.unit}.")
    event = (await events(session, "p2p.po_amended", ticket_number=w.ticket.ticket_number))[0]
    assert event["fields"] == ["quantity"] and event["committed_after"] == str(committed - Decimal("75000.00"))
    assert await session.get(DecisionTrace, uuid.UUID(event["trace_id"])) is not None


@pytest.mark.asyncio
async def test_after_a_quantity_change_the_match_and_the_payment_use_the_new_po(session, identity, tmp_path,
                                                                                monkeypatch):
    """Owner addition 2: match (po_lines), delivery and payment read the current PO; committed is released at the
    amended amount, so the budget ends where it started."""
    w = await world(session, identity, tmp_path, monkeypatch, with_invoices=True)
    start = (await budget(session, w)).committed - w.po.amount_excl_gst        # before this PO
    await amend(session, identity, w, quantity="1")
    await invoice(session, identity, w, qty=1)
    await confirm(session, identity, w)
    [result] = await results(session, w)
    assert result.passed is True                                              # 1 unit invoiced, 1 unit ordered
    w.rt = await session.get(Ticket, w.ticket.id)
    w.ft = await child(session, w.rt, "finance_tracking")
    await pay(session, w)
    assert (await budget(session, w)).committed == max(start, Decimal("0.00"))   # released at the amended amount


# ---------------------------------------------------------------- Deliver by and address
@pytest.mark.asyncio
async def test_only_a_new_deliver_by_resets_the_vendor_date_and_the_timers(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await R.set_date(session, identity, w.agent, w.ticket.ticket_number, w.po.deliver_by, "vendor phoned")
    assert (await po_of(session, w)).delivery_date_status == "confirmed"
    assert await due_po_timers(session, w) == []                              # a date stops the PO timers

    await amend(session, identity, w, delivery_address="Plant 2, Chakan, Pune")   # address only: date kept
    po = await po_of(session, w)
    assert po.delivery_date_status == "confirmed" and po.delivery_address == "Plant 2, Chakan, Pune"
    assert await due_po_timers(session, w) == []
    note = (await notes(session, w.ticket, "customer"))[-1].body
    assert "Chakan" not in note and "delivery address was updated" in note
    event = (await events(session, "p2p.po_amended", ticket_number=w.ticket.ticket_number))[-1]
    assert "Chakan" not in str(event) and event["reset_timers"] is False
    view = await AMEND.versions(session, po)
    assert "Chakan" not in str(view)                                          # the view shows only the field name

    later = po.deliver_by + timedelta(days=5)
    await amend(session, identity, w, deliver_by=later.isoformat())
    po = await po_of(session, w)
    assert (po.deliver_by, po.revision, po.delivery_date_status, po.vendor_delivery_date) == (later, 2, "waiting", None)
    assert [t.kind for t in await due_po_timers(session, w)] == ["po_agent_alert", "po_vendor_reminder"]
    assert (await notes(session, w.ticket, "customer"))[-1].body.endswith(
        f"the delivery is now expected by {AMEND._day(later)}.")


# ---------------------------------------------------------------- refusals
@pytest.mark.asyncio
async def test_what_cannot_be_amended(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    n = w.ticket.ticket_number
    cases = [({"quantity": "3"}, "quantity_not_lower"), ({"quantity": "0"}, "quantity_not_lower"),
             ({"quantity": "abc"}, "quantity_invalid"), ({"unit_price": "1"}, "not_amendable"),
             ({"deliver_by": (today() - timedelta(days=1)).isoformat()}, "date_too_early"),
             ({"quantity": "2"}, "nothing_changed"), ({}, "nothing_changed"),
             ({"quantity": "1", "reason": " "}, "reason_required")]
    for body, code in cases:
        body.setdefault("reason", "x")
        error = await refused(AMEND.amend(session, identity, w.agent, n, body, request_id=None))
        assert error.code == code, body
    error = await refused(AMEND.amend(session, identity, uuid.uuid4(), n, {"quantity": "1", "reason": "x"}))
    assert error.code == "not_assigned_agent"
    assert (await po_of(session, w)).revision == 0                            # nothing changed on a refusal


@pytest.mark.asyncio
async def test_no_amendment_once_delivery_or_an_invoice_is_recorded(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch, with_invoices=True)
    ticket = await session.get(Ticket, w.ticket.id)
    assert await AMEND.can_amend(session, w.po, ticket) == (True, None)
    session.add(DeliveryConfirmation(ticket_id=ticket.id, round=1, po_id=w.po.id, outcome="received_ok",
                                     received_date=today(), recorded_by=str(w.employee),
                                     recorded_by_type="requester", on_behalf_of=w.employee))
    await session.flush()
    assert await AMEND.can_amend(session, w.po, ticket) == (False, "Delivery is already recorded.")
    error = await refused(amend(session, identity, w, quantity="1"))
    assert error.code == "po_not_amendable" and error.message == "Delivery is already recorded."


@pytest.mark.asyncio
async def test_a_delivery_round_or_an_invoice_also_blocks(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch, with_invoices=True)
    await invoice(session, identity, w)                       # the first invoice also starts delivery round 1
    ticket = await session.get(Ticket, w.ticket.id)
    ok, why = await AMEND.can_amend(session, w.po, ticket)
    assert ok is False and why == "An invoice is already received for this PO."
    assert await session.scalar(select(DeliveryRound).where(DeliveryRound.ticket_id == ticket.id)) is not None


@pytest.mark.asyncio
async def test_a_closed_ticket_is_never_amended(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    w.ticket.status = "closed"
    await session.flush()
    error = await refused(amend(session, identity, w, quantity="1"))
    assert error.code == "po_not_amendable" and "closed" in error.message


# ---------------------------------------------------------------- retries and order
@pytest.mark.asyncio
async def test_the_same_request_id_returns_the_same_version(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    first = await amend(session, identity, w, quantity="1", request_id="amend-same")
    again = await amend(session, identity, w, quantity="1", request_id="amend-same")
    assert first["revision"] == 1 and again == {"action": "unchanged", "po_number": w.po.po_number, "revision": 1,
                                                "changes": [{"field": "quantity", "old": "2.000", "new": "1.000"}]}
    assert len(await mails(session, w.ticket, "po_amended")) == 1


@pytest.mark.asyncio
async def test_two_amendments_make_two_versions_in_order(session, identity, tmp_path, monkeypatch):
    """Sequential outcome test (no committing concurrency test, owner rule)."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await amend(session, identity, w, quantity="1.5")
    await amend(session, identity, w, quantity="1")
    po = await po_of(session, w)
    view = await AMEND.versions(session, po)
    assert [v["revision"] for v in view] == [2, 1, 0] and view[0]["current"] is True
    assert [v["quantity"] for v in view] == ["1.000", "1.500", "2.000"]
    assert po.amount_excl_gst == Decimal("75000.00")


@pytest.mark.asyncio
async def test_lock_order_is_po_then_ticket_then_budget(session, identity, tmp_path, monkeypatch):
    """Rolled-back lock test: the SQL FOR UPDATE statements run in the order PO -> ticket -> budget."""
    w = await world(session, identity, tmp_path, monkeypatch)
    from sqlalchemy import event
    seen = []

    def spy(state):
        text = str(state.statement.compile(dialect=session.bind.dialect))
        if "FOR UPDATE" in text:
            for table in ("purchase_orders", "tickets", "budgets"):
                if f"FROM {table}" in text and table not in seen:
                    seen.append(table)

    event.listen(session.sync_session, "do_orm_execute", spy)
    try:
        await amend(session, identity, w, quantity="1")
    finally:
        event.remove(session.sync_session, "do_orm_execute", spy)
    assert seen[:3] == ["purchase_orders", "tickets", "budgets"]


@pytest.mark.asyncio
async def test_the_api_amends_and_serves_every_version(api, session, identity, tmp_path, monkeypatch):  # noqa: F811
    from app.api import tickets as TICKETS
    w = await world(session, identity, tmp_path, monkeypatch)
    monkeypatch.setattr(TICKETS, "get_store", lambda: w.store)
    n = w.ticket.ticket_number
    assert (await api("procurement").post(f"/tickets/{n}/po/amend",
                                          json={"quantity": "1", "reason": "x"})).status_code == 403
    agent = api("finance_support_agent", user_id=w.agent)
    r = await agent.post(f"/tickets/{n}/po/amend", json={"quantity": "1", "reason": "Vendor short"},
                         headers={"X-Request-ID": f"api-{uuid.uuid4()}"})
    assert r.status_code == 200 and r.json()["revision"] == 1, r.text
    po = (await agent.get(f"/tickets/{n}")).json()["po"]
    assert po["revision"] == 1 and po["shown_number"].endswith("Rev 1") and po["can_amend"] is True
    assert [v["revision"] for v in po["versions"]] == [1, 0]
    for revision, name in ((0, ".pdf"), (1, "-Rev1.pdf")):
        pdf = await agent.get(f"/tickets/{n}/po/pdf?revision={revision}")
        assert pdf.status_code == 200 and pdf.headers["cache-control"] == "no-store"
        assert pdf.headers["content-disposition"].endswith(f'{name}"') and pdf.content.startswith(b"%PDF-")
    assert (await agent.get(f"/tickets/{n}/po/pdf?revision=7")).status_code == 404
    r = await agent.post(f"/tickets/{n}/po/amend", json={"unit_price": "1", "reason": "x"})
    assert r.status_code == 422 and r.json()["code"] == "not_amendable"        # checked last: a refusal rolls back
