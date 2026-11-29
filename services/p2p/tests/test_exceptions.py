"""P3.2: exception tickets after a failed match: corrected invoices, returns and replacement rounds, short
deliveries, and the agent's decisions (docs/P2P_DESIGN.md sections 4 stage 10, 6, 13; owner decisions 28/29 Nov).
Every test rolls back."""
import pytest
from sqlalchemy import func, select

from app.models import DeliveryConfirmation, DeliveryRound, EmailMessage, Invoice, Reminder, Ticket
from app.supervisor import exceptions as EXC
from app.supervisor import match as MATCH
from app.tickets import views as V
from app.tools.errors import PurchaseError
from tests.invoice_data import invoice_world, read, send, ticket_of, today
from tests.match_data import cases, child, confirm, facts_for, invoice, results, text_for
from tests.purchase_data import events, make_agent
from tests.test_rfq import mails, notes


async def failed(session, identity, tmp_path, monkeypatch, *, outcome="received_ok", unit=75000, **extra):
    w = await invoice_world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, w, unit=unit)
    await confirm(session, identity, w, outcome, **extra)
    [ex] = await cases(session, w)
    w.ex = ex
    w.ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    return w


async def invoices(session, w) -> list[Invoice]:
    """Oldest first. Rows made in one test transaction share now(), so superseded (older) rows sort first."""
    rows = (await session.scalars(select(Invoice).where(Invoice.po_id == w.po.id).order_by(Invoice.created_at)
                                  .execution_options(populate_existing=True))).all()
    return sorted(rows, key=lambda i: (i.created_at, i.status != "superseded"))


async def refresh(session, row):
    await session.refresh(row)
    return row


# ---------------------------------------------------------------- corrected invoice
@pytest.mark.asyncio
async def test_a_corrected_invoice_supersedes_and_the_match_passes(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    await invoice(session, identity, w, number="INV-0042-R")                    # the corrected invoice
    old, new = await invoices(session, w)
    assert (old.status, old.superseded_by, new.status) == ("superseded", new.id, "complete")
    assert not new.flags.get("second_invoice") and not new.starts_confirmation
    rs = await results(session, w)
    assert [r.passed for r in rs] == [False, True] and rs[1].trigger == "corrected_invoice"
    ex = await refresh(session, w.ex)
    assert (ex.status, ex.resolution) == ("resolved", "match_passed")
    assert (await session.get(Ticket, ex.ex_ticket_id)).status == "closed"
    rt = await ticket_of(session, w)
    assert rt.status == "closed"
    [e] = await events(session, "p2p.invoice_superseded", ticket_number=rt.ticket_number)
    assert (e["old_invoice_id"], e["new_invoice_id"]) == (str(old.id), str(new.id))
    [resolved] = await events(session, "p2p.exception_resolved", ticket_number=w.ex_ticket.ticket_number)
    assert resolved["match_passed"] is True and resolved["resolution"] == "match_passed"
    view = await MATCH.exception_view(session, w.ex_ticket, w.agent)      # the EX panel's "Earlier runs"
    assert (view["status"], view["resolution"]) == ("resolved", "match_passed") and view["resolved_at"]
    assert [r["passed"] for r in view["runs"]] == [False] and view["runs"][0]["difference_text"]
    assert (await V.my_tickets(session, w.employee, number=rt.ticket_number))[0]["delivery"]["match_state"] == \
        "matched_closed"


@pytest.mark.asyncio
async def test_a_corrected_invoice_may_keep_the_vendor_number(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    await invoice(session, identity, w)                                          # same number INV-0042, right price
    old, new = await invoices(session, w)
    assert (old.invoice_number, new.invoice_number, old.status) == ("INV-0042", "INV-0042", "superseded")
    assert (await ticket_of(session, w)).status == "closed"


@pytest.mark.asyncio
async def test_a_corrected_invoice_that_still_differs_keeps_the_same_ex(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    await invoice(session, identity, w, number="INV-0042-R", unit=72000)
    assert [r.passed for r in await results(session, w)] == [False, False]
    assert len(await cases(session, w)) == 1                                     # one open EX per FT
    assert len(await mails(session, w.ex_ticket, "ex_mismatch")) == 2
    [e] = await events(session, "p2p.exception_updated", ticket_number=w.ex_ticket.ticket_number,
                       action="match_failed_again")
    assert (e["previous_kind"], e["kind"]) == ("mismatch", "mismatch")


@pytest.mark.asyncio
async def test_the_same_number_on_another_po_is_still_a_duplicate(session, identity, tmp_path, monkeypatch):
    other = await invoice_world(session, identity, tmp_path, monkeypatch)
    await invoice(session, identity, other)                                       # INV-0042 on another PO
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    theirs = (await invoices(session, other))[0]
    theirs.vendor_id = w.vendor.id                                                # same vendor, same number
    theirs.invoice_number_norm = "INV0099"
    await session.flush()
    result = await send(session, identity, w, text_for(w, number="INV-0099"))
    await read(session, identity, facts_for(w, number="INV-0099"))
    email = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == result["message_id"])
                                 .execution_options(populate_existing=True))
    assert email.flags.get("duplicate_invoice")
    assert len(await invoices(session, w)) == 1


# ---------------------------------------------------------------- return and replacement rounds
@pytest.mark.asyncio
async def test_return_then_replacement_with_the_same_invoice_number(session, identity, tmp_path, monkeypatch):
    """Owner, 28 Nov: the same invoice is reused when its number is the same; the P3.1 duplicate rule must not
    block a replacement round. The requester confirms again (round 2) and the match passes."""
    w = await failed(session, identity, tmp_path, monkeypatch, outcome="damaged")
    assert w.ex.kind == "return"
    rt = await ticket_of(session, w)
    with pytest.raises(PurchaseError) as error:
        await EXC.record_return(session, w.agent, w.ex_ticket.ticket_number, (today().replace(year=today().year + 1))
                                .isoformat(), "picked up")
    assert error.value.code == "invalid_date"
    await EXC.record_return(session, w.agent, w.ex_ticket.ticket_number, today().isoformat(), "courier picked it up")
    assert "return_pending" not in (await V.attention(session, [rt])).get(rt.id, [])
    [e] = await events(session, "p2p.return_recorded", ticket_number=w.ex_ticket.ticket_number)
    assert e["returned_on"] == today().isoformat()
    again = await send(session, identity, w, text_for(w))                       # "Delivered, invoice attached" again
    await read(session, identity, facts_for(w))
    email = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == again["message_id"])
                                 .execution_options(populate_existing=True))
    assert email.flags.get("replacement_delivery") and not email.flags.get("duplicate_invoice")
    assert len(await invoices(session, w)) == 1                                  # reused, not saved again
    rounds = (await session.scalars(select(DeliveryRound).where(DeliveryRound.ticket_id == rt.id)
                                    .order_by(DeliveryRound.round))).all()
    assert [(r.round, r.started_by) for r in rounds] == [(1, "vendor_email"), (2, "vendor_email")]
    customer = [n.body for n in await notes(session, rt, "customer")]
    assert customer[-1] == EXC.REPLACEMENT_NOTE.format(n=rt.ticket_number)
    mine = (await V.my_tickets(session, w.employee, number=rt.ticket_number))[0]["delivery"]
    assert mine["awaiting_confirmation"] and mine["round"] == 2
    assert await session.scalar(select(func.count()).select_from(Reminder).where(
        Reminder.ticket_id == rt.id, Reminder.kind == "delivery_reminder", Reminder.status == "due")) == 3
    await confirm(session, identity, w)                                           # round 2: received fine
    confs = (await session.scalars(select(DeliveryConfirmation).where(DeliveryConfirmation.ticket_id == rt.id)
                                   .order_by(DeliveryConfirmation.round))).all()
    assert [(c.round, c.outcome) for c in confs] == [(1, "damaged"), (2, "received_ok")]
    assert [r.passed for r in await results(session, w)] == [False, True]
    assert (await ticket_of(session, w)).status == "closed"
    assert (await refresh(session, w.ex)).resolution == "match_passed"


@pytest.mark.asyncio
async def test_a_replacement_that_comes_with_a_price_difference_turns_the_ex_into_a_mismatch(
        session, identity, tmp_path, monkeypatch):
    """Owner change 3 (29 Nov): the EX kind follows the latest failure; the earlier kind stays in the note and
    the event."""
    w = await failed(session, identity, tmp_path, monkeypatch, outcome="damaged", unit=70000)
    assert w.ex.kind == "return"
    with pytest.raises(PurchaseError) as error:
        await EXC.delivered(session, w.agent, w.ex_ticket.ticket_number, "   ")
    assert error.value.code == "reason_required"
    done = await EXC.delivered(session, w.agent, w.ex_ticket.ticket_number, "replacement handed over at reception")
    assert done["round"] == 2
    with pytest.raises(PurchaseError) as error:                               # one round at a time
        await EXC.delivered(session, w.agent, w.ex_ticket.ticket_number, "again")
    assert error.value.code == "waiting_for_requester"
    await confirm(session, identity, w)
    ex = await refresh(session, w.ex)
    assert (ex.kind, ex.status) == ("mismatch", "open")
    [e] = await events(session, "p2p.exception_updated", ticket_number=w.ex_ticket.ticket_number,
                       action="match_failed_again")
    assert (e["previous_kind"], e["kind"]) == ("return", "mismatch")
    work = [n.body for n in await notes(session, w.ex_ticket, "work")]
    assert any("return and replacement -> invoice does not match" in b for b in work)
    rt = await ticket_of(session, w)
    assert [n.body for n in await notes(session, rt, "customer")][-1] == \
        MATCH.CUSTOMER_NOTES["mismatch"].format(n=rt.ticket_number)


# ---------------------------------------------------------------- short delivery
@pytest.mark.asyncio
async def test_short_close_undelivered_then_a_corrected_invoice_for_the_received_qty(
        session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, outcome="short_quantity", quantity_received="1")
    assert w.ex.kind == "short"
    done = await EXC.close_undelivered(session, w.agent, w.ex_ticket.ticket_number, "vendor out of stock", identity)
    assert done["undelivered_quantity"] == "1" and done["match"] == {"passed": False}   # invoice still says 2
    ex = await refresh(session, w.ex)
    assert ex.kind == "mismatch" and str(ex.undelivered_closed_qty.normalize()) == "1"
    assert [r.basis for r in await results(session, w)] == ["po_qty", "received_qty"]
    # the same words for the expected quantity in the work note, the vendor email and the Match panel
    expected = "Line 1 quantity: expected 1 (PO 2, 1 closed), invoice 2, received 1"
    total = "Grand total (incl. GST): expected ₹88,500 (for the quantity received), invoice ₹1,77,000"
    rt = await ticket_of(session, w)
    note = [n.body for n in await notes(session, rt, "work") if n.body.startswith("Three-way match failed")][-1]
    assert expected in note and total in note
    mail = (await mails(session, w.ex_ticket, "ex_mismatch"))[-1]
    assert expected in mail.body and total in mail.body
    panel = await MATCH.match_view(session, rt)
    assert panel["latest"]["difference_text"] == [expected, total]
    rows = {r["field"]: r for r in panel["latest"]["rows"]}
    assert (rows["quantity"]["po"], rows["quantity"]["expected"], rows["quantity"]["closed"]) == ("2", "1", "1")
    assert (rows["grand_total"]["po"], rows["grand_total"]["expected"]) == ("177000", "88500")
    await invoice(session, identity, w, number="INV-0042-R", qty=1)              # corrected invoice for 1
    assert [r.passed for r in await results(session, w)] == [False, False, True]
    assert (await ticket_of(session, w)).status == "closed"
    ft = await session.get(Ticket, ex.ft_ticket_id)
    assert any("Undelivered quantity closed" in n.body for n in await notes(session, ft, "work"))


@pytest.mark.asyncio
async def test_short_the_vendor_sends_the_rest(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, outcome="short_quantity", quantity_received="1")
    await EXC.rest_coming(session, w.agent, w.ex_ticket.ticket_number)
    assert (await refresh(session, w.ex)).rest_expected
    await send(session, identity, w, text_for(w))                                # the rest, same invoice INV-0042
    await read(session, identity, facts_for(w))
    rt = await ticket_of(session, w)
    assert [n.body for n in await notes(session, rt, "customer")][-1] == EXC.REST_NOTE.format(n=rt.ticket_number)
    await confirm(session, identity, w)                                           # everything received now
    assert [r.passed for r in await results(session, w)] == [False, True]
    assert (await ticket_of(session, w)).status == "closed"


@pytest.mark.asyncio
async def test_short_actions_are_only_for_short_exceptions(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    for call in (EXC.rest_coming(session, w.agent, w.ex_ticket.ticket_number),
                 EXC.close_undelivered(session, w.agent, w.ex_ticket.ticket_number, "x", identity),
                 EXC.record_return(session, w.agent, w.ex_ticket.ticket_number, today().isoformat(), "x"),
                 EXC.delivered(session, w.agent, w.ex_ticket.ticket_number, "x")):
        with pytest.raises(PurchaseError) as error:
            await call
        assert error.value.code == "wrong_exception_kind"


# ---------------------------------------------------------------- the agent's decision
@pytest.mark.asyncio
async def test_close_as_resolved_closes_the_ex_and_the_rt(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    other = await make_agent(session, identity)
    with pytest.raises(PurchaseError) as error:
        await EXC.resolve(session, other, w.ex_ticket.ticket_number, "credit note")
    assert error.value.code == "not_assigned_agent"
    with pytest.raises(PurchaseError) as error:
        await EXC.resolve(session, w.agent, w.ex_ticket.ticket_number, " ")
    assert error.value.code == "reason_required"
    rt = await ticket_of(session, w)
    session.add(Reminder(kind="delivery_reminder", ticket_id=rt.id, po_id=w.po.id, seq=9, due_at=w.po.created_at))
    await session.flush()
    done = await EXC.resolve(session, w.agent, w.ex_ticket.ticket_number, "credit note CN-7 received for 10,000")
    assert done["match_passed"] is False
    ex = await refresh(session, w.ex)
    assert (ex.status, ex.resolution, ex.resolved_by) == ("resolved", "agent_resolved", str(w.agent))
    rt = await ticket_of(session, w)
    assert rt.status == "closed"
    assert [n.body for n in await notes(session, rt, "customer")][-1] == f"Your request {rt.ticket_number} is now closed."
    ft = await session.get(Ticket, ex.ft_ticket_id)
    due = (await invoices(session, w))[0].due_date
    ft_notes = [n.body for n in await notes(session, ft, "work")]
    assert ft_notes[-2] == (
        f"Match not passed; closed by agent decision: credit note CN-7 received for 10,000. Ready for payment on "
        f"{due:%d %b %Y}.")                                                       # owner change 2
    assert ft_notes[-1].startswith("Payable for ") and "Match not passed" in ft_notes[-1]   # P4.1 schedule()
    assert await session.scalar(select(func.count()).select_from(Reminder).where(
        Reminder.ticket_id == rt.id, Reminder.status == "due")) == 0           # owner change 4
    [e] = await events(session, "p2p.exception_resolved", ticket_number=w.ex_ticket.ticket_number)
    assert e["match_passed"] is False and e["resolution"] == "agent_resolved" and e["trace_id"]
    view = await MATCH.finance_view(session, ft)
    assert (view["match_passed"], view["closed_by_agent_decision"], view["ready_for_payment"]) == (False, True, True)
    with pytest.raises(PurchaseError) as error:
        await EXC.resolve(session, w.agent, w.ex_ticket.ticket_number, "again")
    assert error.value.code == "exception_closed"
    assert (await V.my_tickets(session, w.employee, number=rt.ticket_number))[0]["delivery"]["match_state"] == "closed"


@pytest.mark.asyncio
async def test_email_the_vendor_again(session, identity, tmp_path, monkeypatch):
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    await EXC.email_vendor(session, w.agent, w.ex_ticket.ticket_number, identity)
    assert len(await mails(session, w.ex_ticket, "ex_mismatch")) == 2
    assert len(await events(session, "p2p.exception_vendor_emailed", ticket_number=w.ex_ticket.ticket_number)) == 1


@pytest.mark.asyncio
async def test_reassigning_the_rt_moves_its_ft_and_ex(session, identity, tmp_path, monkeypatch):
    from app.tools import ticket as T
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    other = await make_agent(session, identity)
    rt = await ticket_of(session, w)
    await T.reassign(session, identity, rt, other, actor=w.agent, reason="leave")
    ft = await child(session, rt, "finance_tracking")
    assert ft.assigned_agent_id == other
    assert (await session.get(Ticket, w.ex.ex_ticket_id)).assigned_agent_id == other
    with pytest.raises(PurchaseError) as error:
        await T.reassign(session, identity, ft, w.agent, actor=other, reason="x")
    assert error.value.code == "follows_rt"            # the RT is open: the FT follows it (owner, 29 Nov)
    with pytest.raises(PurchaseError) as error:
        await T.reassign(session, identity, await session.get(Ticket, w.ex.ex_ticket_id), w.agent, actor=other,
                         reason="x")
    assert error.value.code == "not_assignable"        # an EX is never reassigned alone


@pytest.mark.asyncio
async def test_agent_load_counts_only_rt_tickets(session, identity, tmp_path, monkeypatch):
    from app.tools import ticket as T
    w = await failed(session, identity, tmp_path, monkeypatch, unit=70000)
    load = {row["agent"]: row["open_tickets"] for row in await T._agent_load(session)}
    rt_count = await session.scalar(select(func.count()).select_from(Ticket).where(
        Ticket.assigned_agent_id == w.agent, Ticket.ticket_type == "rt", Ticket.status.not_in(T.CLOSED)))
    assert load[w.agent] == rt_count                                             # FT and EX are not counted
