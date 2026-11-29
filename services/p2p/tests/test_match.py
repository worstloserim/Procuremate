"""P3.2: the three-way match after the invoice and the delivery answer (docs/P2P_DESIGN.md section 4 stage 10,
sections 5, 6, 7, 13; owner decisions 28/29 Nov). Every test rolls back; nothing is left in the dev database."""
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import event, func, select, text

from app.models import DecisionTrace, EmailMessage, Invoice, Reminder, Ticket
from app.settings import get_settings
from app.supervisor import invoices as INV
from app.supervisor import match as MATCH
from app.tickets import views as V
from app.tools.errors import PurchaseError
from tests.invoice_data import invoice_world, read, send, ticket_of
from tests.match_data import cases, child, confirm, facts_for, invoice, results, text_for
from tests.purchase_data import events
from tests.test_rfq import mails, notes


async def world(session, identity, tmp_path, monkeypatch):
    return await invoice_world(session, identity, tmp_path, monkeypatch)


def bodies(rows) -> list[str]:
    return [n.body for n in rows]


@pytest.mark.asyncio
async def test_match_passes_closes_the_rt_and_opens_the_ft(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    done = await confirm(session, identity, w)
    assert done["match"] == {"passed": True, "round": 1}
    rt = await ticket_of(session, w)
    assert rt.status == "closed"
    assert bodies(await notes(session, rt, "customer"))[-1] == MATCH.PASS_NOTE
    [r] = await results(session, w)
    assert (r.passed, r.differences, r.basis, str(r.tolerance_inr), r.round, r.trigger) == (
        True, [], "po_qty", "1.00", 1, "confirmation")
    ft = await child(session, rt, "finance_tracking")
    assert ft.ticket_number.startswith("FT") and len(ft.ticket_number) == 9
    assert (ft.status, ft.assigned_agent_id, ft.requisition_id) == ("in_progress", w.agent, rt.requisition_id)
    due = (await session.scalar(select(Invoice).where(Invoice.po_id == w.po.id))).due_date
    ft_notes = bodies(await notes(session, ft, "work"))
    assert f"Ready for payment on {due:%d %b %Y}" in ft_notes[-2]
    assert ft_notes[-1].startswith("Payable for ") and f"Pay by {due:%d %b %Y}" in ft_notes[-1]   # P4.1
    assert len(await mails(session, ft, "match_passed")) == 1                   # section 7: the agent is told
    assert await session.scalar(select(func.count()).select_from(Reminder).where(
        Reminder.ticket_id == rt.id, Reminder.status == "due")) == 0          # owner change 4
    [e] = await events(session, "p2p.match_passed", ticket_number=rt.ticket_number)
    assert e["ft_ticket_number"] == ft.ticket_number and e["tolerance_inr"] == "1.00" and "@" not in str(e)
    trace = await session.get(DecisionTrace, uuid.UUID(e["trace_id"]))
    assert trace.kind == "match_result" and trace.decided_by_type == "bot"
    assert await cases(session, w) == []
    mine = (await V.my_tickets(session, w.employee, number=rt.ticket_number))[0]["delivery"]
    assert mine["match_state"] == "matched_closed"


@pytest.mark.asyncio
async def test_ft_and_ex_numbers_come_from_their_own_sequences(session):
    from app.tickets.numbers import next_ticket_number
    ft1, ft2 = await next_ticket_number(session, "FT"), await next_ticket_number(session, "FT")
    ex1 = await next_ticket_number(session, "EX")
    assert ft1.startswith("FT") and ex1.startswith("EX") and len(ft1) == len(ex1) == 9
    assert int(ft2[2:]) == int(ft1[2:]) + 1                     # never reused (a rollback leaves a gap)


@pytest.mark.asyncio
async def test_price_mismatch_raises_one_ex_and_emails_the_vendor(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w, unit=70000)                  # complete invoice, but not the PO price
    assert (await session.scalar(select(Invoice).where(Invoice.po_id == w.po.id))).status == "complete"
    await confirm(session, identity, w)
    rt = await ticket_of(session, w)
    assert rt.status == "pending"
    [r] = await results(session, w)
    assert not r.passed and [d["field"] for d in r.differences] == ["unit_price", "grand_total"]
    [ex] = await cases(session, w)
    ft = await child(session, rt, "finance_tracking")
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    assert (ex.kind, ex.status, ex.ft_ticket_id) == ("mismatch", "open", ft.id)
    assert ex_ticket.ticket_number.startswith("EX") and ex_ticket.assigned_agent_id == w.agent
    assert await child(session, ft, "exception") is not None                   # EX is a child of the FT
    [mail] = await mails(session, ex_ticket, "ex_mismatch")
    assert mail.to_addresses == [w.vendor.quote_email] and mail.cc_user_ids == [w.agent]
    assert f"{w.po.po_number} / {rt.ticket_number}" in mail.subject and f"{w.po.po_number} / {rt.ticket_number}" \
        in mail.body
    assert "Line 1 unit price (excl. GST): PO ₹75,000, invoice ₹70,000" in mail.body
    for word in ("bank", "ifsc", "account"):                 # never bank details in a vendor email
        assert word not in mail.body.lower()
    assert bodies(await notes(session, rt, "customer"))[-1] == \
        f"The vendor is correcting the invoice for {rt.ticket_number}; we will update you."
    [e] = await events(session, "p2p.match_failed", ticket_number=rt.ticket_number)
    assert e["kind"] == "mismatch" and e["differences"][0] == {"line_no": 1, "field": "unit_price", "po": "75000",
                                                                 "invoice": "70000", "received": None}
    assert "@" not in str(e)
    [raised] = await events(session, "p2p.exception_raised", rt_ticket_number=rt.ticket_number)
    assert raised["ticket_number"] == ex_ticket.ticket_number
    flags = (await V.attention(session, [rt, ex_ticket]))
    assert "exception_open" in flags[rt.id] and "exception_open" in flags[ex_ticket.id]
    mine = (await V.my_tickets(session, w.employee, number=rt.ticket_number))[0]
    assert mine["delivery"]["match_state"] == "vendor_correcting" and "70000" not in str(mine)
    with pytest.raises(PurchaseError) as error:                  # one answer per round (the RT stays Pending)
        await confirm(session, identity, w)
    assert error.value.code == "already_confirmed"


@pytest.mark.asyncio
async def test_short_quantity_raises_a_short_ex(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    await confirm(session, identity, w, "short_quantity", quantity_received="1")
    [r] = await results(session, w)
    assert [d["field"] for d in r.differences] == ["quantity_received"]
    [ex] = await cases(session, w)
    assert ex.kind == "short"
    [mail] = await mails(session, await session.get(Ticket, ex.ex_ticket_id), "ex_short")
    assert "We received 1 of 2 each" in mail.body and "send the remaining 1 each" in mail.body
    assert "corrected invoice for the 1 received" in mail.body
    assert (await ticket_of(session, w)).status == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, words", [("damaged", "arrived damaged"), ("wrong_item", "is the wrong item")])
async def test_damaged_or_wrong_item_is_a_return(session, identity, tmp_path, monkeypatch, outcome, words):
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    await confirm(session, identity, w, outcome)
    [ex] = await cases(session, w)
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    assert ex.kind == "return"
    [mail] = await mails(session, ex_ticket, "ex_return")
    assert words in mail.body and "collect it and send a replacement" in mail.body
    assert "also differs" not in mail.body                        # the invoice itself matches the PO
    rt = await ticket_of(session, w)
    assert "will be returned to the vendor and replaced" in bodies(await notes(session, rt, "customer"))[-1]
    flags = await V.attention(session, [rt, ex_ticket])
    assert {"exception_open", "return_pending"} <= set(flags[rt.id]) and "return_pending" in flags[ex_ticket.id]
    mine = (await V.my_tickets(session, w.employee, number=rt.ticket_number))[0]["delivery"]
    assert mine["match_state"] == "return_replace" and not mine["awaiting_confirmation"]


@pytest.mark.asyncio
async def test_an_invoice_that_needs_review_waits_until_it_is_correct(session, identity, tmp_path, monkeypatch):
    """Owner, 28 Nov: an invoice in needs_review waits. The match runs at the later of the two (here: the
    agent's correction after the requester's answer)."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await send(session, identity, w, text_for(w))
    await read(session, identity, facts_for(w, number="INV-9999"))   # not in the vendor's text: needs review
    [inv] = list((await session.scalars(select(Invoice).where(Invoice.po_id == w.po.id))).all())
    assert inv.status == "needs_review"
    await confirm(session, identity, w)
    assert await results(session, w) == []
    rt = await ticket_of(session, w)
    assert (await MATCH.match_view(session, rt))["waiting"] == "invoice_needs_review"
    await INV.correct_field(session, w.agent, rt.ticket_number, inv.id, "invoice_number", "INV-9999",
                            "checked the PDF")
    [r] = await results(session, w)
    assert r.passed and r.trigger == "invoice_corrected"
    assert (await ticket_of(session, w)).status == "closed"


@pytest.mark.asyncio
async def test_a_second_invoice_blocks_the_match_until_it_is_set_aside(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    await invoice(session, identity, w, number="INV-0043")                    # second, different invoice
    both = list((await session.scalars(select(Invoice).where(Invoice.po_id == w.po.id))).all())
    first, second = sorted(both, key=lambda i: bool(i.flags.get("second_invoice")))
    assert second.flags.get("second_invoice") and second.status == "needs_review"
    await confirm(session, identity, w)
    assert await results(session, w) == []                                    # blocked (owner, 29 Nov)
    rt = await ticket_of(session, w)
    view = await INV.delivery_panel(session, rt)
    assert sorted(i["can_set_aside"] for i in view["invoices"]) == [False, True]
    assert (await MATCH.match_view(session, rt))["waiting"] == "second_invoice"
    done = await INV.set_aside(session, w.agent, rt.ticket_number, second.id, "sent by mistake, same order")
    assert done["status"] == "set_aside" and done["match"] == {"passed": True}
    second = await session.scalar(select(Invoice).where(Invoice.id == second.id)
                                  .execution_options(populate_existing=True))
    assert (second.status, second.set_aside_reason) == ("set_aside", "sent by mistake, same order")
    [r] = await results(session, w)
    assert r.invoice_id == first.id and r.passed and r.trigger == "set_aside"
    [e] = await events(session, "p2p.invoice_set_aside", ticket_number=rt.ticket_number)
    assert e["invoice_id"] == str(second.id)
    assert rt.id not in await INV.needs_review(session, [rt.id])


@pytest.mark.asyncio
async def test_a_set_aside_number_is_still_a_duplicate(session, identity, tmp_path, monkeypatch):
    """Owner change 1 (29 Nov): the duplicate index skips only superseded invoices; a set-aside invoice keeps its
    number, so the same vendor number again is a duplicate (no double-payment path)."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    await invoice(session, identity, w, number="INV-0043")
    second = next(i for i in (await session.scalars(select(Invoice).where(Invoice.po_id == w.po.id))).all()
                  if i.flags.get("second_invoice"))
    await INV.set_aside(session, w.agent, w.ticket.ticket_number, second.id, "sent by mistake")
    again = await send(session, identity, w, text_for(w, number="INV-0043"))
    await read(session, identity, facts_for(w, number="INV-0043"))
    email = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == again["message_id"])
                                 .execution_options(populate_existing=True))
    assert email.flags.get("duplicate_invoice")
    assert await session.scalar(select(func.count()).select_from(Invoice).where(Invoice.po_id == w.po.id)) == 2
    # the database says the same: a second live row with that number is refused
    with pytest.raises(Exception) as error:
        async with session.begin_nested():
            await session.execute(text(
                "INSERT INTO invoices (po_id, ticket_id, vendor_id, email_id, status, invoice_number_norm) "
                "VALUES (:po, :t, :v, :e, 'complete', 'INV0043')"),
                {"po": w.po.id, "t": w.ticket.id, "v": w.vendor.id, "e": email.id})
    assert "ux_invoices_vendor_number" in str(error.value)


@pytest.mark.asyncio
async def test_the_match_locks_the_po_row(session, identity, tmp_path, monkeypatch):
    """The rolled-back lock test: the confirmation path takes the PO row FOR UPDATE before the match result is
    written, so the invoice path (which also locks the PO first) waits for it."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    statements = []
    sync_engine = (await session.connection()).sync_engine

    def watch(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", watch)
    try:
        await confirm(session, identity, w)
    finally:
        event.remove(sync_engine, "before_cursor_execute", watch)
    lock = next(i for i, s in enumerate(statements) if "FROM purchase_orders" in s and "FOR UPDATE" in s)
    insert = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO match_results"))
    assert lock < insert
    xmax = await session.scalar(text("SELECT xmax::text FROM purchase_orders WHERE id = :id"), {"id": w.po.id})
    assert xmax != "0"


@pytest.mark.asyncio
async def test_invoice_and_confirmation_together_give_one_result_and_one_ex(session, identity, tmp_path, monkeypatch):
    """The sequential outcome test: both triggers run (answer first, then the invoice correction; then both again
    and the worker's catch-up) -> exactly one match result and one EX ticket."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await send(session, identity, w, text_for(w, unit=70000))
    await read(session, identity, facts_for(w, number="INV-9999", unit=70000))        # needs review
    inv = await session.scalar(select(Invoice).where(Invoice.po_id == w.po.id))
    await confirm(session, identity, w)                                                # trigger 1: waits
    await INV.correct_field(session, w.agent, w.ticket.ticket_number, inv.id, "invoice_number", "INV-9999",
                            "checked")                                                 # trigger 2: runs
    po = w.po
    rt = await ticket_of(session, w)
    for trigger in ("confirmation", "invoice_reviewed"):                               # both again
        again = await MATCH.maybe_run(session, rt, po, trigger=trigger)
        assert again is not None and not again.passed
    assert await MATCH.catch_up(session, identity=identity, only=[rt.id]) == 0      # already matched
    assert len(await results(session, w)) == 1
    assert len(await cases(session, w)) == 1
    ex_tickets = await session.scalar(select(func.count()).select_from(Ticket).where(
        Ticket.requisition_id == rt.requisition_id, Ticket.ticket_type == "exception"))
    assert ex_tickets == 1
    assert len(await events(session, "p2p.exception_raised", rt_ticket_number=rt.ticket_number)) == 1


@pytest.mark.asyncio
async def test_the_catch_up_matches_a_missed_answer(session, identity, tmp_path, monkeypatch):
    """p0013 / a cancelled timer: an answer that was never matched is matched by the worker's catch-up."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    monkeypatch.setattr(MATCH, "maybe_run", _skip(MATCH.maybe_run))      # as if the trigger was missed
    await confirm(session, identity, w)
    monkeypatch.undo()
    assert await results(session, w) == []
    assert await MATCH.catch_up(session, identity=identity, only=[w.ticket.id]) == 1
    [r] = await results(session, w)
    assert r.passed and r.trigger == "catch_up"


async def _written(session, ticket_ids, outbox_after: int) -> dict:
    """Everything the sweep could write for these tickets (scoped, so other processes on the dev DB never count)."""
    from app.models import ExceptionCase, MatchResult, OutboxEvent, TicketNote, TraceLink
    rts = (await session.scalars(select(Ticket).where(Ticket.id.in_(ticket_ids)))).all()
    numbers = [t.ticket_number for t in rts]
    reqs = [t.requisition_id for t in rts]
    events_ = [e for e in (await session.scalars(select(OutboxEvent).where(OutboxEvent.id > outbox_after))).all()
               if e.payload.get("ticket_number") in numbers or e.payload.get("rt_ticket_number") in numbers]
    count = lambda q: session.scalar(select(func.count()).select_from(q.subquery()))  # noqa: E731
    return {
        "notes": await count(select(TicketNote.id).join(Ticket, Ticket.id == TicketNote.ticket_id)
                             .where(Ticket.requisition_id.in_(reqs))),
        "emails": await count(select(EmailMessage.id).join(Ticket, Ticket.id == EmailMessage.ticket_id)
                              .where(Ticket.requisition_id.in_(reqs))),
        "results": await count(select(MatchResult.id).where(MatchResult.ticket_id.in_(ticket_ids))),
        "tickets": await count(select(Ticket.id).where(Ticket.requisition_id.in_(reqs))),
        "exceptions": await count(select(ExceptionCase.id).where(ExceptionCase.rt_ticket_id.in_(ticket_ids))),
        "traces": await count(select(TraceLink.trace_id).where(TraceLink.entity_type == "ticket",
                                                              TraceLink.entity_id.in_(numbers))),
        "events": len(events_),
    }


@pytest.mark.asyncio
async def test_the_sweep_writes_nothing_while_the_match_cannot_run(session, identity, tmp_path, monkeypatch):
    """Owner check 2: invoice needs review / second invoice not set aside / no answer for the latest round -> two
    sweeps write no note, event, email, ticket, trace or match result."""
    from app.models import OutboxEvent
    from app.supervisor import exceptions as EXC
    # 1. invoice needs review, requester answered
    a = await world(session, identity, tmp_path, monkeypatch)
    await send(session, identity, a, text_for(a))
    await read(session, identity, facts_for(a, number="INV-9999"))
    await confirm(session, identity, a)
    # 2. second invoice not set aside, requester answered
    b = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, b)
    await invoice(session, identity, b, number="INV-0043")
    await confirm(session, identity, b)
    # 3. a return: round 2 started, no answer to it yet
    c = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, c)
    await confirm(session, identity, c, "damaged")
    [ex] = await cases(session, c)
    await EXC.delivered(session, c.agent, (await session.get(Ticket, ex.ex_ticket_id)).ticket_number, "swapped")
    ids = [a.ticket.id, b.ticket.id, c.ticket.id]
    start = await session.scalar(select(func.coalesce(func.max(OutboxEvent.id), 0)))
    before = await _written(session, ids, start)
    for _ in range(2):
        assert await MATCH.catch_up(session, identity=identity, only=ids) == 0
    assert await _written(session, ids, start) == before
    assert (await MATCH.match_view(session, await ticket_of(session, a)))["waiting"] == "invoice_needs_review"
    assert (await MATCH.match_view(session, await ticket_of(session, b)))["waiting"] == "second_invoice"
    assert (await MATCH.match_view(session, await ticket_of(session, c)))["waiting"] == "delivery_not_confirmed"


@pytest.mark.asyncio
async def test_the_sweep_locks_po_then_ticket_with_skip_locked(session, identity, tmp_path, monkeypatch):
    """Owner check 3 (rolled-back lock test): PO first, then the ticket, both FOR UPDATE SKIP LOCKED; the invoice is
    only read (never locked) by the match."""
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    monkeypatch.setattr(MATCH, "maybe_run", _skip(MATCH.maybe_run))
    await confirm(session, identity, w)
    monkeypatch.undo()
    statements = []
    sync_engine = (await session.connection()).sync_engine

    def watch(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", watch)
    try:
        assert await MATCH.catch_up(session, identity=identity, only=[w.ticket.id]) == 1
    finally:
        event.remove(sync_engine, "before_cursor_execute", watch)
    locks = [s for s in statements if "FOR UPDATE" in s]
    assert "FROM purchase_orders" in locks[0] and "SKIP LOCKED" in locks[0]
    assert "FROM tickets" in locks[1] and "SKIP LOCKED" in locks[1]
    assert not any("FROM invoices" in s for s in locks)


@pytest.mark.asyncio
async def test_the_sweep_skips_a_locked_po_and_keeps_to_its_batch(session, identity, tmp_path, monkeypatch):
    worlds = []
    for _ in range(2):
        w = await world(session, identity, tmp_path, monkeypatch)
        await invoice(session, identity, w)
        monkeypatch.setattr(MATCH, "maybe_run", _skip(MATCH.maybe_run))
        await confirm(session, identity, w)
        monkeypatch.undo()
        worlds.append(w)
    ids = [w.ticket.id for w in worlds]
    assert await MATCH.catch_up(session, identity=identity, only=ids, limit=1) == 1       # one per tick
    done = [len(await results(session, w)) for w in worlds]
    assert sorted(done) == [0, 1]
    left = worlds[done.index(0)]
    # a PO that another transaction holds is skipped (SKIP LOCKED gives no row): nothing is written for it
    real_scalar = session.scalar

    async def po_busy(statement, *args, **kwargs):
        if "FROM purchase_orders" in str(statement) and "SKIP LOCKED" in str(statement.compile(
                dialect=session.bind.dialect)):
            return None
        return await real_scalar(statement, *args, **kwargs)
    monkeypatch.setattr(session, "scalar", po_busy)
    assert await MATCH.catch_up(session, identity=identity, only=ids) == 0
    monkeypatch.setattr(session, "scalar", real_scalar)
    assert len(await results(session, left)) == 0
    assert await MATCH.catch_up(session, identity=identity, only=ids) == 1                 # next tick


def _skip(real):
    async def skip(session, ticket, po, *, trigger, **kwargs):
        return None if trigger == "confirmation" else await real(session, ticket, po, trigger=trigger, **kwargs)
    return skip


@pytest.mark.asyncio
async def test_the_match_due_timer_runs_the_match(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w)
    monkeypatch.setattr(MATCH, "maybe_run", _skip(MATCH.maybe_run))
    await confirm(session, identity, w)
    monkeypatch.undo()
    reminder = Reminder(kind="match_due", ticket_id=w.ticket.id, po_id=w.po.id, seq=1,
                        due_at=datetime.now(timezone.utc))
    session.add(reminder)
    await session.flush()
    assert await MATCH.run_one(session, reminder.id, reminder.due_at, get_settings(), identity) == 1
    [r] = await results(session, w)
    assert r.passed and r.trigger == "catch_up" and reminder.status == "done"
