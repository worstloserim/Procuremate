"""P3.1: the requester's delivery confirmation and its reminders (docs/P2P_DESIGN.md section 4 stage 9, sections 6,
7, 13; owner decisions 28 Nov). Every test rolls back."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import DeliveryConfirmation, DeliveryLine, Invoice, Reminder
from app.settings import get_settings
from app.supervisor import approval as A
from app.supervisor import delivery as D
from app.tickets import views as V
from app.tools.errors import PurchaseError
from tests.invoice_data import delivered, invoice_world, ticket_of, today
from tests.purchase_data import events, make_agent
from tests.test_rfq import mails, notes


async def confirmation(session, w):
    return await session.scalar(select(DeliveryConfirmation).where(DeliveryConfirmation.ticket_id == w.ticket.id)
                                .execution_options(populate_existing=True))


async def acknowledgement(session, w) -> str:
    """The customer note that acknowledges the answer (P3.2: the match adds its own note after it)."""
    return next(n.body for n in reversed(await notes(session, w.ticket, "customer"))
                if n.body.startswith("Thank you. We have noted"))


async def due_delivery_reminders(session, w):
    return (await session.scalars(select(Reminder).where(Reminder.ticket_id == w.ticket.id, Reminder.status == "due",
                                                         Reminder.kind.in_(D.KINDS)))).all()


@pytest.mark.asyncio
async def test_received_and_fine_with_the_default_date(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await delivered(session, identity, w)
    mine = (await V.my_tickets(session, w.employee, number=w.ticket.ticket_number))[0]["delivery"]
    assert mine["awaiting_confirmation"] and mine["quantity_ordered"] == "2" and mine["unit"] == "each"
    assert set(mine) == {"awaiting_confirmation", "quantity_ordered", "unit", "answer", "answer_text",
                         "received_date", "recorded_by_type", "round", "match_state"}   # no amounts, no vendor
    done = await D.confirm(session, identity, w.employee, w.ticket.ticket_number.lower(), {"outcome": "received_ok"})
    assert done["confirmation"]["outcome"] == "received_ok"
    c = await confirmation(session, w)
    assert (c.received_date, c.recorded_by_type, c.description) == (today(), "requester", None)
    lines = (await session.scalars(select(DeliveryLine).where(DeliveryLine.confirmation_id == c.id))).all()
    assert [(str(l.quantity_received.normalize()), l.condition) for l in lines] == [("2", "ok")]
    assert c.invoice_id == (await session.scalar(select(Invoice.id).where(Invoice.po_id == w.po.id)))
    assert await due_delivery_reminders(session, w) == []                   # reminders stop
    assert await acknowledgement(session, w) == (
        f"Thank you. We have noted that you received the item for {w.ticket.ticket_number} on "
        f"{today().strftime('%d %b %Y')}.")
    assert (await ticket_of(session, w)).status == "closed"                  # P3.2: the invoice matches, closed
    event_ = (await events(session, "p2p.delivery_confirmed", ticket_number=w.ticket.ticket_number))[0]
    assert event_["outcome"] == "received_ok" and event_["lines"][0]["received"] == "2" and "@" not in str(event_)
    assert await mails(session, w.ticket, "delivery_problem") == []          # Q7: only problem answers email
    with pytest.raises(PurchaseError) as error:
        await D.confirm(session, identity, w.employee, w.ticket.ticket_number, {"outcome": "damaged",
                                                                                 "description": "x"})
    assert error.value.code == "ticket_closed"            # P3.2: the invoice matched, so the RT is closed
    with pytest.raises(PurchaseError) as error:                              # the agent only while no answer
        await D.record(session, identity, w.agent, w.ticket.ticket_number, {"outcome": "received_ok"}, "phone")
    assert error.value.code == "ticket_closed"            # P3.2: the invoice matched, so the RT is closed
    mine = (await V.my_tickets(session, w.employee, number=w.ticket.ticket_number))[0]["delivery"]
    assert not mine["awaiting_confirmation"] and mine["answer"] == "received_ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, text", [("damaged", "arrived damaged"), ("wrong_item", "a wrong item")])
async def test_damaged_or_wrong_needs_a_description_and_tells_the_agent(session, identity, tmp_path, monkeypatch,
                                                                        outcome, text):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await delivered(session, identity, w)
    with pytest.raises(PurchaseError) as error:
        await D.confirm(session, identity, w.employee, w.ticket.ticket_number, {"outcome": outcome})
    assert error.value.code == "invalid_fields"
    assert error.value.details["errors"][0]["field"] == "description"
    await D.confirm(session, identity, w.employee, w.ticket.ticket_number,
                    {"outcome": outcome, "description": "Screen cracked, box torn"})
    c = await confirmation(session, w)
    assert c.outcome == outcome and c.description == "Screen cracked, box torn"
    assert text in await acknowledgement(session, w)
    assert "follow up with the vendor" in await acknowledgement(session, w)
    note = next(n for n in await notes(session, w.ticket, "work") if n.body.startswith("Delivery of"))
    work = note.body
    assert "answered by the requester" in work and "Screen cracked" in work
    # P3.1 fix 3: the requester is the author (the finance view shows "Requester", never "Agent")
    assert (note.author_id, note.author_type) == (str(w.employee), "person")
    assert V.note_view(note)["author_id"] == str((await ticket_of(session, w)).requester_id)
    sent = await mails(session, w.ticket, "delivery_problem")
    assert len(sent) == 1 and sent[0].to_user_ids == [w.agent]             # Q7: one work note and one email
    event_ = (await events(session, "p2p.delivery_confirmed", ticket_number=w.ticket.ticket_number))[0]
    assert "Screen cracked" not in str(event_) and event_["has_description"] is True


@pytest.mark.asyncio
async def test_short_quantity_and_date_rules(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await delivered(session, identity, w)
    n = w.ticket.ticket_number
    bad = [({"outcome": "short_quantity", "description": "one box"}, "quantity_received"),
           ({"outcome": "short_quantity", "description": "one box", "quantity_received": "2"}, "quantity_received"),
           ({"outcome": "short_quantity", "description": "one box", "quantity_received": "-1"}, "quantity_received"),
           ({"outcome": "received_ok", "received_date": (today() + timedelta(days=1)).isoformat()}, "received_date"),
           ({"outcome": "received_ok", "received_date": (w.po.po_date - timedelta(days=1)).isoformat()},
            "received_date"),
           ({"outcome": "received_ok", "received_date": "28-11-2026"}, "received_date")]
    for body, field in bad:
        with pytest.raises(PurchaseError) as error:
            await D.confirm(session, identity, w.employee, n, body)
        assert error.value.code == "invalid_fields" and field in str(error.value.details), body
    await D.confirm(session, identity, w.employee, n, {"outcome": "short_quantity", "quantity_received": "1",
                                                      "description": "only one box came"})
    c = await confirmation(session, w)
    [line] = (await session.scalars(select(DeliveryLine).where(DeliveryLine.confirmation_id == c.id))).all()
    assert (str(line.quantity_ordered.normalize()), str(line.quantity_received.normalize()), line.condition) == \
        ("2", "1", "short")
    assert f"you received 1 of 2 each for {n}" in await acknowledgement(session, w)


@pytest.mark.asyncio
async def test_only_the_requester_answers(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    n = w.ticket.ticket_number
    with pytest.raises(PurchaseError) as error:                              # nothing delivered yet
        await D.confirm(session, identity, w.employee, n, {"outcome": "received_ok"})
    assert error.value.code == "not_awaiting_delivery"
    await delivered(session, identity, w)
    for someone in (w.manager, w.partner, w.agent):
        with pytest.raises(PurchaseError) as error:
            await D.confirm(session, identity, someone, n, {"outcome": "received_ok"})
        assert error.value.code == "ticket_not_found"
    assert await confirmation(session, w) is None


@pytest.mark.asyncio
async def test_the_assigned_agent_records_for_the_requester(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await delivered(session, identity, w)
    n = w.ticket.ticket_number
    other = await make_agent(session, identity)
    with pytest.raises(PurchaseError) as error:
        await D.record(session, identity, other, n, {"outcome": "received_ok"}, "confirmed by phone")
    assert error.value.code == "not_assigned_agent"
    with pytest.raises(PurchaseError) as error:
        await D.record(session, identity, w.agent, n, {"outcome": "received_ok"}, "   ")
    assert error.value.code == "reason_required"
    await D.record(session, identity, w.agent, n, {"outcome": "received_ok"}, "confirmed by phone 98765 43210")
    c = await confirmation(session, w)
    agent_name = identity.people[w.agent]["full_name"]
    requester_name = identity.people[w.employee]["full_name"]
    assert (c.recorded_by, c.recorded_by_type, c.on_behalf_of) == (str(w.agent), "agent", w.employee)
    assert (c.recorded_by_name, c.on_behalf_of_name) == (agent_name, requester_name)
    assert (await acknowledgement(session, w)).endswith("This was recorded by the finance agent on your behalf.")
    work = next(n.body for n in await notes(session, w.ticket, "work") if n.body.startswith("Delivery of"))
    assert f"recorded by {agent_name} on behalf of {requester_name}" in work
    event_ = (await events(session, "p2p.delivery_confirmed", ticket_number=n))[0]
    assert event_["by_type"] == "agent" and "98765" not in event_["reason"]   # masked in the audit event
    with pytest.raises(PurchaseError) as error:
        await D.confirm(session, identity, w.employee, n, {"outcome": "received_ok"})
    assert error.value.code == "ticket_closed"            # P3.2: the invoice matched, so the RT is closed


@pytest.mark.asyncio
async def test_reminders_for_three_days_then_the_agent_on_day_four(session, identity, tmp_path, monkeypatch):
    scaled = get_settings().model_copy(update={"time_scale": 1440})       # one day = one minute
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    from tests.invoice_data import facts, invoice_text, read, send
    await send(session, identity, w, invoice_text(w))
    await read(session, identity, facts(w), settings=scaled)
    start = (await session.scalar(select(Invoice).where(Invoice.po_id == w.po.id))).created_at
    n = w.ticket.ticket_number
    for minute in (1, 2, 3):
        await A.run_due(session, now=start + timedelta(minutes=minute, seconds=10), identity=identity,
                        settings=scaled)
    reminders = [b.body for b in await notes(session, w.ticket, "customer") if b.body.startswith("Reminder:")]
    assert len(reminders) == 3 and "If we do not hear from you" in reminders[-1]
    assert "If we do not hear" not in reminders[0]
    assert await mails(session, w.ticket, "delivery_agent_alert") == []
    assert "delivery_unconfirmed" not in (await V.attention(session, [await ticket_of(session, w)])).get(
        w.ticket.id, [])
    await A.run_due(session, now=start + timedelta(minutes=4, seconds=10), identity=identity, settings=scaled)
    alert = await mails(session, w.ticket, "delivery_agent_alert")
    assert len(alert) == 1 and alert[0].to_user_ids == [w.agent]
    assert "has not confirmed the delivery" in (await notes(session, w.ticket, "work"))[-1].body
    assert "delivery_unconfirmed" in (await V.attention(session, [await ticket_of(session, w)]))[w.ticket.id]
    assert len(await events(session, "p2p.delivery_reminder_sent", ticket_number=n)) == 3
    await A.run_due(session, now=start + timedelta(minutes=10), identity=identity, settings=scaled)
    assert len(await mails(session, w.ticket, "delivery_agent_alert")) == 1   # once
    await D.record(session, identity, w.agent, n, {"outcome": "received_ok"}, "confirmed by phone")
    assert "delivery_unconfirmed" not in (await V.attention(session, [await ticket_of(session, w)])).get(
        w.ticket.id, [])


@pytest.mark.asyncio
async def test_no_reminder_after_an_answer(session, identity, tmp_path, monkeypatch):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await delivered(session, identity, w)
    await D.confirm(session, identity, w.employee, w.ticket.ticket_number, {"outcome": "received_ok"})
    assert await A.run_due(session, now=(await ticket_of(session, w)).updated_at + timedelta(days=5),
                           identity=identity) == 0
    assert [b for b in await notes(session, w.ticket, "customer") if b.body.startswith("Reminder:")] == []
