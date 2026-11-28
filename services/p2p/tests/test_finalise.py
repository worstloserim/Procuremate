"""P2.3: finalise the quote, stage 7 (docs/P2P_DESIGN.md sections 4 stage 7, 6, 7, 10, 13, 14; owner decisions
28 Nov). Supervisor called directly with the test session, a fake Identity and the fake Chat of P2.2.

Test world: 2 units; the partner approved the estimate 80,000 x 2 = Rs 1,60,000 (excl. GST)."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.filestore.object_store import LocalFolderStore
from app.models import DecisionTrace, PartnerApproval, Reminder, Selection, TraceLink
from app.settings import get_settings
from app.supervisor import approval as A
from app.supervisor import finalise as FIN
from app.supervisor import purchase_order as PO
from app.supervisor import quotes as Q
from app.tickets import views as V
from app.tools import check as CHECK
from app.tools.errors import PurchaseError
from tests.po_data import set_default_terms, set_po_company
from tests.purchase_data import events, make_agent, make_world, only_these_agents
from tests.quote_data import DECLINED, FakeChat, declined_text, now_plus, reader, reply
from tests.test_rfq import give_emails, mails, notes, only_these_reminders, raise_and_approve, rows

HOUR = timedelta(hours=1)


async def build(session, identity, tmp_path, monkeypatch, *, need_by_days: int = 20):
    monkeypatch.setattr(Q, "get_store", lambda: LocalFolderStore(tmp_path))
    monkeypatch.setattr(PO, "get_store", lambda: LocalFolderStore(tmp_path))   # P2.4: the PO PDF
    await set_po_company(session)                                               # P2.4: the PO can be raised
    await set_default_terms(session)
    await only_these_agents(session)
    await only_these_reminders(session)
    w = await make_world(session, identity)
    w.agent = await make_agent(session, identity)
    w.vendors = await give_emails(session, w.item)
    w.ticket, w.rfq = await raise_and_approve(session, identity, w,
                                              need_by=(date.today() + timedelta(days=need_by_days)).isoformat())
    return w


@pytest_asyncio.fixture
async def fw(session, identity, tmp_path, monkeypatch):
    return await build(session, identity, tmp_path, monkeypatch)


def quote(unit: int, *, gst: int = 18, delivery: int = 7, validity: int = 30) -> tuple[str, dict]:
    """A complete vendor reply for 2 units: (text, what the fake model reads from it)."""
    total = CHECK._money(Decimal(unit) * 2 * (1 + Decimal(gst) / 100))
    text = (f"Unit price Rs. {unit}, GST {gst}%, total Rs. {CHECK.plain(total)}, delivery {delivery} days, "
            f"valid {validity} days, payment 30 days after invoice")
    return text, {"declined": False, "unit_price": unit, "gst_percent": gst, "total": str(total),
                  "delivery_days": delivery, "validity_days": validity, "payment_terms": "30 days after invoice",
                  "currency": "INR"}


async def answer(session, identity, w, vendor, unit=None, **kw):
    """The vendor replies and the P2P worker reads it (unit=None: the vendor declines)."""
    if unit is None:
        text, facts = declined_text(f"{w.ticket.ticket_number} / {vendor.vendor_code}"), DECLINED
    else:
        text, facts = quote(unit, **kw)
    result = await reply(session, w, w.ticket, vendor, text)
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    return uuid.UUID(result["quote_id"])


async def selection(session, w) -> Selection | None:
    return await session.scalar(select(Selection).where(Selection.rfq_id == w.rfq.id)
                                .execution_options(populate_existing=True))


async def trace_links(session, trace_id) -> set[tuple[str, str]]:
    return {(t.entity_type, t.entity_id) for t in (await session.scalars(
        select(TraceLink).where(TraceLink.trace_id == trace_id))).all()}


# ---------------------------------------------------------------- the rule (plain code)
def test_recommendation_rule_need_by_and_ties():
    today, need_by = date(2026, 12, 1), date(2026, 12, 10)

    def c(code, amount, delivery, validity=30):
        return {"quote_id": code, "vendor_code": code, "amount_excl_gst": str(amount), "delivery_days": delivery,
                "validity_days": validity}
    late_cheap, in_time = c("V1", 100000, 15), c("V2", 120000, 7)
    r = CHECK.recommend([late_cheap, in_time], need_by=need_by, today=today)
    assert r.pick["vendor_code"] == "V2" and r.meets_need_by is True
    assert r.rule == "Lowest amount ₹1,20,000 excl. GST of 1 usable quote that can deliver by 10 Dec 2026."
    r = CHECK.recommend([late_cheap, c("V3", 110000, 20)], need_by=need_by, today=today)
    assert r.pick["vendor_code"] == "V1" and r.meets_need_by is False and r.rule.startswith("No usable quote can")
    # ties: shorter delivery, then longer validity, then vendor code
    r = CHECK.recommend([c("V9", 100, 5, 30), c("V8", 100, 4, 10), c("V7", 100, 4, 20)], need_by=need_by, today=today)
    assert [x["vendor_code"] for x in r.ranked] == ["V7", "V8", "V9"]
    r = CHECK.recommend([c("VB", 100, 4, 20), c("VA", 100, 4, 20)], need_by=need_by, today=today)
    assert r.pick["vendor_code"] == "VA"
    assert CHECK.recommend([], need_by=need_by, today=today).pick is None


def test_ten_percent_rule_compares_excl_gst_and_exactly_ten_is_fine():
    approved = Decimal("160000")
    assert not CHECK.needs_reapproval(Decimal("176000"), approved, Decimal("10"))
    assert CHECK.needs_reapproval(Decimal("176000.01"), approved, Decimal("10"))
    assert CHECK.increase_pct(Decimal("176002"), approved) == Decimal("10.00")
    # P2.3a: when round 2 is needed the shown value rounds UP (10.00125% -> 10.01%), never "equal to the limit"
    assert CHECK.increase_pct(Decimal("176002"), approved, round_up=True) == Decimal("10.01")
    assert CHECK.increase_pct(Decimal("176000"), approved, round_up=False) == Decimal("10.00")
    assert CHECK.increase_pct(Decimal("176000"), approved, round_up=True) == Decimal("10.00")   # exact: no change


def test_change_text_says_above_or_below_never_a_minus_sign():
    """P2.5a (owner 28 Nov): the same words in the Finalise box, the Approvals tab and the round-2 email."""
    assert CHECK.change_text(Decimal("-1.25")) == "1.25% below the approved amount"
    assert CHECK.change_text(Decimal("10.01")) == "10.01% above the approved amount"
    assert CHECK.change_text("-6.25") == "6.25% below the approved amount"
    assert CHECK.change_text(Decimal("12.5")) == "12.50% above the approved amount"
    assert CHECK.change_text(Decimal("0.00")) == "same as the approved amount"


# ---------------------------------------------------------------- when the recommendation comes
@pytest.mark.asyncio
async def test_early_recommendation_when_every_vendor_answered(session, identity, fw):
    w = fw
    a, b, c = w.vendors
    await answer(session, identity, w, a, 78000)
    await answer(session, identity, w, b, 75000)
    assert await selection(session, w) is None                       # c has not answered yet
    await answer(session, identity, w, c)                             # c declines -> everyone answered
    s = await selection(session, w)
    assert s.status == "recommended" and s.trigger == "all_answered" and s.meets_need_by is True
    assert s.rule.startswith("Lowest amount ₹1,50,000 excl. GST of 2 usable quotes")
    assert [x["vendor_code"] for x in s.inputs] == [a.vendor_code, b.vendor_code]
    mail = (await mails(session, w.ticket, "rfq_recommendation"))[0]
    assert mail.to_user_ids == [w.agent] and f"can I finalise {b.vendor_code}?" in mail.subject
    assert "We received 2 usable quotes" in mail.body and "<- recommended" in mail.body
    assert "Vendor | Amount excl. GST | Total incl. GST | Delivery | Validity | Payment terms" in mail.body
    assert "below the minimum of 3" in mail.body
    work = (await notes(session, w.ticket, "work"))[-1].body
    assert "this one is best" in work and "Can I finalise it?" in work
    trace = await session.get(DecisionTrace, s.recommend_trace_id)
    assert trace.kind == "quote_recommended" and trace.decided_by_type == "bot"
    assert trace.proposal["vendor_code"] == b.vendor_code and len(trace.context["candidates"]) == 2
    assert ("vendor", b.vendor_code) in await trace_links(session, trace.id)
    event = (await events(session, "p2p.quote_recommended", ticket_number=w.ticket.ticket_number))[0]
    assert event["trigger"] == "all_answered" and event["declined"] == 1 and "@" not in str(event)


@pytest.mark.asyncio
async def test_48h_marks_no_reply_and_recommends(session, identity, fw):
    w = fw
    a = w.vendors[0]
    await answer(session, identity, w, a, 78000)
    await A.run_due(session, now=w.rfq.sent_at + 48 * HOUR, identity=identity)
    s = await selection(session, w)
    assert s.status == "recommended" and s.trigger == "timer_48h"
    assert sorted(r.status for r in await rows(session, w.rfq)) == ["no_reply", "no_reply", "replied"]
    assert (await events(session, "p2p.vendor_no_reply", ticket_number=w.ticket.ticket_number))[0]["trigger"] == \
        "timer_48h"


@pytest.mark.asyncio
async def test_go_ahead_from_the_24h_check_only_by_the_assigned_agent(session, identity, fw):
    w = fw
    await answer(session, identity, w, w.vendors[0], 78000)
    with pytest.raises(PurchaseError) as error:
        await FIN.go_ahead(session, identity, w.agent, w.ticket.ticket_number, now=w.rfq.sent_at + HOUR)
    assert error.value.code == "too_early"
    other = await make_agent(session, identity)
    with pytest.raises(PurchaseError) as error:
        await FIN.go_ahead(session, identity, other, w.ticket.ticket_number, now=w.rfq.sent_at + 25 * HOUR)
    assert error.value.status == 403 and "Reassign" in error.value.message
    done = await FIN.go_ahead(session, identity, w.agent, w.ticket.ticket_number, now=w.rfq.sent_at + 25 * HOUR)
    assert done["selection_status"] == "recommended" and (await selection(session, w)).trigger == "go_ahead"
    with pytest.raises(PurchaseError) as error:
        await FIN.go_ahead(session, identity, w.agent, w.ticket.ticket_number, now=w.rfq.sent_at + 26 * HOUR)
    assert error.value.code == "already_recommended"


async def due_of_ticket(session, ticket) -> list[Reminder]:
    return list((await session.scalars(select(Reminder).where(Reminder.ticket_id == ticket.id,
                                                              Reminder.status == "due"))).all())


@pytest.mark.asyncio
async def test_all_declined_closes_the_ticket(session, identity, fw):
    """P2.3a (owner decision 28 Nov): every asked vendor declined -> closed in the same transaction."""
    w = fw
    for v in w.vendors:
        await answer(session, identity, w, v)
    await session.refresh(w.ticket)
    await session.refresh(w.rfq)
    s = await selection(session, w)
    assert s.status == "closed" and s.chosen_quote_id is None                  # P2.4 (p0010): closed, no choice
    assert (await events(session, "p2p.selection_closed", ticket_number=w.ticket.ticket_number))[0]["reason"] == \
        "all_declined"
    assert w.ticket.status == "closed" and w.rfq.status == "closed" and w.rfq.closed_at is not None
    customer = (await notes(session, w.ticket, "customer"))[-1].body
    assert customer == (f"Vendors could not supply the item for your request {w.ticket.ticket_number}, so the request "
                        "is closed. You can raise a new request for a different item, or ask finance support for help.")
    assert not any(v.vendor_code in customer or v.name in customer for v in w.vendors)
    assert (await notes(session, w.ticket, "work"))[-1].body == "All 3 vendors declined; the ticket is closed."
    fyi = await mails(session, w.ticket, "rfq_all_declined")
    assert len(fyi) == 1 and fyi[0].to_user_ids == [w.agent] and "ticket closed" in fyi[0].subject
    assert await mails(session, w.ticket, "rfq_no_usable_quote") == []
    assert await due_of_ticket(session, w.ticket) == []                # 18 h, 24 h, 48 h timers all stopped
    number = w.ticket.ticket_number
    event = (await events(session, "p2p.no_usable_quote", ticket_number=number))[0]
    assert event["reason"] == "all_declined" and event["ticket_closed"] is True
    assert (await events(session, "p2p.rfq_closed", ticket_number=number))[0]["reason"] == "all_declined"
    assert any(e["new_status"] == "closed" for e in await events(session, "p2p.ticket_status_changed",
                                                                 ticket_number=number))
    # the timers that were due run later and do nothing
    assert await A.run_due(session, now=w.rfq.sent_at + 49 * HOUR, identity=identity) == 0
    with pytest.raises(PurchaseError) as error:
        await FIN.go_ahead(session, identity, w.agent, number, now=w.rfq.sent_at + 25 * HOUR)
    assert error.value.code == "rfq_closed"


@pytest.mark.asyncio
async def test_some_declined_and_no_reply_keeps_the_agent_path(session, identity, fw):
    w = fw
    for v in w.vendors[:2]:
        await answer(session, identity, w, v)                          # 2 decline, the third never replies
    await A.run_due(session, now=w.rfq.sent_at + 48 * HOUR, identity=identity)
    await session.refresh(w.ticket)
    assert (await selection(session, w)).status == "no_usable_quote" and w.ticket.status == "in_progress"
    assert len(await mails(session, w.ticket, "rfq_no_usable_quote")) == 1
    assert await mails(session, w.ticket, "rfq_all_declined") == []
    event = (await events(session, "p2p.no_usable_quote", ticket_number=w.ticket.ticket_number))[0]
    assert event["reason"] == "none_usable" and event["no_reply"] == 1


# ---------------------------------------------------------------- timers (P2.3a item 7)
@pytest.mark.asyncio
async def test_vendor_reminder_skips_vendors_who_replied_or_declined(session, identity, fw):
    w = fw
    a, b, c = w.vendors
    await answer(session, identity, w, a, 78000)
    await answer(session, identity, w, b)                              # declined
    await A.run_due(session, now=w.rfq.sent_at + 18 * HOUR + timedelta(seconds=1), identity=identity)
    sent = await mails(session, w.ticket, "rfq_reminder")
    assert [m.vendor_id for m in sent] == [c.id]


@pytest.mark.asyncio
async def test_48h_after_no_usable_quote_sends_nothing_again(session, identity, fw):
    w = fw
    text, facts = quote(78000)
    facts["payment_terms"] = None                                      # incomplete
    await reply(session, w, w.ticket, w.vendors[0], text.replace(", payment 30 days after invoice", ""))
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    done = await FIN.go_ahead(session, identity, w.agent, w.ticket.ticket_number, now=w.rfq.sent_at + 25 * HOUR)
    assert done["selection_status"] == "no_usable_quote"
    await A.run_due(session, now=w.rfq.sent_at + 48 * HOUR + timedelta(seconds=1), identity=identity)
    assert len(await mails(session, w.ticket, "rfq_no_usable_quote")) == 1
    assert await mails(session, w.ticket, "rfq_recommendation") == []
    assert len(await events(session, "p2p.no_usable_quote", ticket_number=w.ticket.ticket_number)) == 1


@pytest.mark.asyncio
async def test_go_ahead_after_a_reviewed_quote_is_corrected_and_marked_complete(session, identity, fw):
    w = fw
    text, facts = quote(78000)
    facts.update(delivery_days=5, validity_days=45)                    # neither number is in the vendor's text
    result = await reply(session, w, w.ticket, w.vendors[0], text)
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    qid = uuid.UUID(result["quote_id"])
    await Q.correct_field(session, w.agent, w.ticket, qid, "delivery_days", "7", "checked the PDF", identity=identity)
    done = await Q.mark_complete(session, w.agent, w.ticket, qid, "validity confirmed by phone", identity=identity)
    assert done["changed"] is True
    assert await selection(session, w) is None                         # two vendors have not answered
    await FIN.go_ahead(session, identity, w.agent, w.ticket.ticket_number, now=w.rfq.sent_at + 25 * HOUR)
    s = await selection(session, w)
    assert s.status == "recommended" and s.recommended_quote_id == qid and s.trigger == "go_ahead"


@pytest.mark.asyncio
async def test_no_usable_quote_at_48h_then_the_agent_completes_one_and_goes_ahead(session, identity, fw):
    w = fw
    v = w.vendors[0]
    text, facts = quote(78000)
    facts["payment_terms"] = None                                   # incomplete
    result = await reply(session, w, w.ticket, v, text.replace(", payment 30 days after invoice", ""))
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    await A.run_due(session, now=w.rfq.sent_at + 48 * HOUR, identity=identity)
    assert (await selection(session, w)).status == "no_usable_quote"
    assert "Please complete a quote" in (await mails(session, w.ticket, "rfq_no_usable_quote"))[0].body
    await Q.correct_field(session, w.agent, w.ticket, uuid.UUID(result["quote_id"]), "payment_terms", "30 days",
                          "phone", identity=identity)
    await FIN.go_ahead(session, identity, w.agent, w.ticket.ticket_number, now=w.rfq.sent_at + 49 * HOUR)
    assert (await selection(session, w)).status == "recommended"


# ---------------------------------------------------------------- finalise
async def recommended_world(session, identity, w, units=(78000, 75000)):
    ids = [await answer(session, identity, w, v, u) for v, u in zip(w.vendors, units)]
    for v in w.vendors[len(units):]:
        await answer(session, identity, w, v)
    return ids


@pytest.mark.asyncio
async def test_finalise_the_recommended_quote_within_ten_percent(session, identity, fw):
    w = fw
    _, best = await recommended_world(session, identity, w)
    done = await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None)
    assert done["action"] == "po_raised" and done["ticket_status"] == "in_progress"   # P2.4: PO at once
    s = await selection(session, w)
    assert (s.status, s.amount_excl_gst, s.amount_incl_gst) == ("po_raised", Decimal("150000.00"),
                                                               Decimal("177000.00"))
    assert s.approved_amount == Decimal("160000.00") and s.increase_pct == Decimal("-6.25")
    assert w.rfq.status == "closed" and w.rfq.closed_at is not None
    trace = await session.get(DecisionTrace, s.finalise_trace_id)
    assert trace.kind == "quote_finalised" and trace.decided_by == str(w.agent)
    assert trace.resolution["followed_recommendation"] is True
    customer = (await notes(session, w.ticket, "customer"))[-1].body
    assert customer == (f"The purchase order for your request {w.ticket.ticket_number} has been raised; please wait "
                        "for delivery.")                             # P2.4: one note, not also "vendor selected"
    assert not any("A vendor is selected" in n.body for n in await notes(session, w.ticket, "customer"))
    assert not any(v.vendor_code in customer or v.name in customer for v in w.vendors) and "1,50,000" not in customer
    timers = (await session.scalars(select(Reminder).where(Reminder.rfq_id == w.rfq.id, Reminder.status == "due"))).all()
    assert timers == []                     # 18 h / 24 h / 48 h stopped at finalise, quote_validity at the PO
    stopped = (await session.scalars(select(Reminder.kind).where(Reminder.rfq_id == w.rfq.id,
                                                                 Reminder.status == "cancelled"))).all()
    assert set(FIN.OPEN_RFQ_TIMERS) <= set(stopped)                 # P2.3a 7d: each one cancelled, not run
    with pytest.raises(PurchaseError) as error:                      # the RFQ is closed: later replies refused
        await reply(session, w, w.ticket, w.vendors[2], quote(70000)[0])
    assert error.value.code == "closed_reference"
    again = await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None)
    assert again["action"] == "unchanged"                            # rule 12
    assert "@" not in str(await events(session, "p2p.quote_finalised", ticket_number=w.ticket.ticket_number))


@pytest.mark.asyncio
async def test_another_quote_needs_a_reason(session, identity, fw):
    w = fw
    other, best = await recommended_world(session, identity, w)
    with pytest.raises(PurchaseError) as error:
        await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, other, "  ")
    assert error.value.code == "reason_required"
    await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, other, "better warranty, call 9876543210")
    s = await selection(session, w)
    trace = await session.get(DecisionTrace, s.finalise_trace_id)
    assert trace.resolution["followed_recommendation"] is False and "9876543210" not in trace.resolution["reason"]
    assert trace.proposal["quote_id"] == str(best)
    assert any("Not the recommended quote" in n.body for n in await notes(session, w.ticket, "work"))


@pytest.mark.asyncio
async def test_finalise_refusals(session, identity, fw):
    w = fw
    first, best = await recommended_world(session, identity, w)
    other = await make_agent(session, identity)
    with pytest.raises(PurchaseError) as error:
        await FIN.finalise(session, identity, other, w.ticket.ticket_number, best, None)
    assert error.value.code == "not_assigned_agent"
    received = (await V.ticket_detail(session, w.ticket))["rfq"]["vendors"]
    later = w.rfq.sent_at + 40 * 24 * HOUR                           # validity is 30 days
    with pytest.raises(PurchaseError) as error:
        await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None, now=later)
    assert error.value.code == "quote_expired"
    # a newer reply from the first vendor supersedes the quote that was compared
    await reply(session, w, w.ticket, w.vendors[0], quote(77000)[0])
    with pytest.raises(PurchaseError) as error:
        await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, first, "x")
    assert error.value.code == "quote_superseded"
    newest = next(v for v in (await V.ticket_detail(session, w.ticket))["rfq"]["vendors"]
                  if v["vendor_code"] == w.vendors[0].vendor_code)["quote"]
    with pytest.raises(PurchaseError) as error:                      # still being read
        await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, uuid.UUID(newest["quote_id"]), "x")
    assert error.value.code == "quote_not_complete"
    assert received


# ---------------------------------------------------------------- the 10% rule and round 2
@pytest.mark.asyncio
async def test_exactly_ten_percent_more_needs_no_new_approval(session, identity, fw):
    w = fw
    q = await answer(session, identity, w, w.vendors[0], 88000)       # 1,76,000 = +10.00%
    for v in w.vendors[1:]:
        await answer(session, identity, w, v)
    done = await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, q, None)
    assert done["action"] == "po_raised" and done["increase_pct"] == "10.00"


@pytest.mark.asyncio
async def test_gst_is_not_counted_in_the_ten_percent_rule(session, identity, fw):
    w = fw
    q = await answer(session, identity, w, w.vendors[0], 80000, gst=40)   # incl. GST 2,24,000, excl. 1,60,000
    for v in w.vendors[1:]:
        await answer(session, identity, w, v)
    assert (await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, q, None))["action"] == \
        "po_raised"


async def round2(session, identity, w):
    q = await answer(session, identity, w, w.vendors[0], 88001)       # 1,76,002 = +10.0012%
    for v in w.vendors[1:]:
        await answer(session, identity, w, v)
    return await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, q, None)


@pytest.mark.asyncio
async def test_an_old_row_stored_before_the_round_up_shows_10_01_without_a_data_change(session, identity, fw):
    """P3.1 fix 4 (RT0002535): a selection saved before P2.3a holds 10.00 although it went to round 2. Every view
    (Finalise box, Approvals tab, round-2 lines) shows 10.01 from the stored amounts; the stored row stays as it is."""
    w = fw
    await round2(session, identity, w)
    s = await selection(session, w)
    s.increase_pct = Decimal("10.00")                     # as the P2.3 code (half-up) stored it
    await session.flush()
    assert FIN.shown_increase_pct(s) == Decimal("10.01")
    assert (await V.ticket_detail(session, w.ticket))["rfq"]["selection"]["increase_pct"] == "10.01"
    tab = await A.list_for_partner(session, w.partner, "pending")
    assert next(a for a in tab if a["ticket_number"] == w.ticket.ticket_number)["round2"]["increase_pct"] == "10.01"
    assert "10.01% above the approved amount" in " ".join(await FIN.reapproval_lines(session, s))
    assert (await selection(session, w)).increase_pct == Decimal("10.00")      # no data change
    # exactly 10% (no round 2) still shows 10.00; below shows the plain value
    s.amount_excl_gst, s.reapproval_id = Decimal("176000.00"), None
    assert FIN.shown_increase_pct(s) == Decimal("10.00")


@pytest.mark.asyncio
async def test_more_than_ten_percent_goes_to_the_partner_again_and_approval_readies_the_po(session, identity, fw):
    w = fw
    done = await round2(session, identity, w)
    assert done["action"] == "awaiting_reapproval" and w.ticket.status == "awaiting_partner_approval"
    approval = await A.latest_approval(session, w.ticket)
    assert (approval.round, approval.amount, approval.amount_basis) == (2, Decimal("176002.00"), "final_quote")
    email = (await mails(session, w.ticket, "approval_request"))[-1]
    assert email.subject == (f"Second approval needed: {w.ticket.ticket_number} - final price above the approved "
                             "estimate")
    assert (await mails(session, w.ticket, "approval_request"))[0].subject.startswith("Approval needed:")  # round 1
    for text in ("This is a second approval", "Approved before: ₹1,60,000 excl. GST",
                 "Final quote: ₹1,76,002 excl. GST", "10.01% above the approved amount", "took the recommended quote"):
        assert text in email.body, text
    assert "% more" not in email.body                                     # P2.5a: one wording everywhere
    tab = (await A.list_for_partner(session, w.partner, "pending"))
    mine = next(a for a in tab if a["ticket_number"] == w.ticket.ticket_number)
    assert mine["round"] == 2 and mine["round2"]["approved_amount"] == "160000.00"
    assert mine["round2"]["vendor_code"] == w.vendors[0].vendor_code and mine["round2"]["increase_pct"] == "10.01"
    assert (await V.ticket_detail(session, w.ticket))["rfq"]["selection"]["increase_pct"] == "10.01"   # Finalise box
    customer = (await notes(session, w.ticket, "customer"))[-1].body
    assert "must approve it again" in customer and "1,76" not in customer and w.vendors[0].vendor_code not in customer

    await A.decide(session, identity, w.partner, w.ticket.ticket_number, A.APPROVE)
    s = await selection(session, w)
    assert s.status == "po_raised" and w.ticket.status == "in_progress"     # P2.4: the PO follows round 2
    assert any(n.body.startswith("Second approval (round 2) given by ") for n in await notes(session, w.ticket, "work"))
    customer = (await notes(session, w.ticket, "customer"))[-1].body      # one note for approval and PO
    assert " is approved by " in customer and customer.endswith(
        ". The purchase order has been raised; please wait for delivery.")
    assert len(await mails(session, w.ticket, "rfq")) == 3                     # no new RFQ (A4)
    assert (await events(session, "p2p.ready_for_po", ticket_number=w.ticket.ticket_number))[0]["by_reapproval"]


@pytest.mark.asyncio
async def test_round_two_rejected_or_expired_closes_the_ticket(session, identity, fw):
    w = fw
    await round2(session, identity, w)
    assert any(r.kind == "quote_validity" for r in await due_of_ticket(session, w.ticket))
    await A.decide(session, identity, w.partner, w.ticket.ticket_number, A.REJECT, "too expensive")
    assert w.ticket.status == "closed" and (await selection(session, w)).status == "closed"
    assert await due_of_ticket(session, w.ticket) == []               # P2.3a 7c: quote_validity included
    work = (await notes(session, w.ticket, "work"))[-1].body
    assert work.startswith("Second approval (round 2) rejected by ") and work.endswith("Reason: too expensive")


@pytest.mark.asyncio
async def test_round_two_expiry_closes(session, identity, tmp_path, monkeypatch):
    w = await build(session, identity, tmp_path, monkeypatch)
    await round2(session, identity, w)
    approval = await A.latest_approval(session, w.ticket)
    before = len(await notes(session, w.ticket, "customer"))
    await A.run_due(session, now=approval.expires_at + HOUR, identity=identity)
    await session.refresh(w.ticket)
    assert w.ticket.status == "closed" and (await selection(session, w)).status == "closed"
    assert (await session.get(PartnerApproval, approval.id)).status == "expired"
    assert await due_of_ticket(session, w.ticket) == []               # P2.3a 7c: quote_validity included
    texts = [n.body for n in (await notes(session, w.ticket, "customer"))[before:]]
    assert len(texts) == 3 and all("final price" in t and "₹" not in t for t in texts)     # 2 reminders + close
    assert texts[0].endswith("has not approved the final price yet; please ask them to approve it, otherwise this "
                             "ticket closes on day 3.")
    assert texts[-1] == (f"Your request {w.ticket.ticket_number} is closed because the partner did not approve the "
                         "final price within 3 days. You can raise a new request in the chat.")


# ---------------------------------------------------------------- budget (stage 3 again)
@pytest.mark.asyncio
async def test_budget_short_holds_then_check_again(session, identity, fw):
    w = fw
    _, best = await recommended_world(session, identity, w)
    w.budget.amount = Decimal("100000")
    done = await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None)
    assert done["action"] == "on_hold_budget" and w.ticket.status == "in_progress"
    held = (await V.ticket_detail(session, w.ticket))["rfq"]["selection"]       # P2.3a: "approved ₹1,60,000"
    assert held["approved_amount"] == "160000.00" and held["increase_pct"] == "-6.25"
    customer = (await notes(session, w.ticket, "customer"))[-1].body
    assert "on hold until the project budget is arranged" in customer and "₹" not in customer
    event = (await events(session, "p2p.final_budget_short", ticket_number=w.ticket.ticket_number))[0]
    assert (event["shortfall"], event["first"]) == ("50000.00", True)
    again = await FIN.budget_recheck(session, identity, w.agent, w.ticket.ticket_number)
    assert again["action"] == "on_hold_budget"
    assert sum("on hold until" in n.body for n in await notes(session, w.ticket, "customer")) == 1   # once
    w.budget.amount = Decimal("1000000")
    assert (await FIN.budget_recheck(session, identity, w.agent, w.ticket.ticket_number))["action"] == "po_raised"
    with pytest.raises(PurchaseError) as error:
        await FIN.budget_recheck(session, identity, w.agent, w.ticket.ticket_number)
    assert error.value.code == "not_on_hold"


# ---------------------------------------------------------------- validity before the PO (Q3)
@pytest.mark.asyncio
async def test_chosen_quote_expiring_before_the_po_alerts_the_agent(session, identity, fw):
    w = fw
    q = await answer(session, identity, w, w.vendors[0], 78000, validity=3)
    for v in w.vendors[1:]:
        await answer(session, identity, w, v)
    w.vendors[0].quote_email = None                                  # P2.4: so the PO waits (po_on_hold)
    await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, q, None)
    s = await selection(session, w)
    assert s.status == "po_on_hold" and s.po_hold_reason == "no_quote_email"
    assert await A.run_due(session, now=s.quote_expires_at - HOUR, identity=identity) == 0
    assert await A.run_due(session, now=s.quote_expires_at + HOUR, identity=identity) == 1
    alert = await mails(session, w.ticket, "quote_validity_expired")
    assert len(alert) == 1 and alert[0].to_user_ids == [w.agent]
    assert "no purchase order has been sent yet" in (await notes(session, w.ticket, "work"))[-1].body
    assert await events(session, "p2p.quote_validity_expired", ticket_number=w.ticket.ticket_number)


# ---------------------------------------------------------------- requester and agent views
@pytest.mark.asyncio
async def test_views(session, identity, fw):
    w = fw
    _, best = await recommended_world(session, identity, w)
    panel = (await V.ticket_detail(session, w.ticket))["rfq"]
    assert panel["selection"]["status"] == "recommended" and panel["can_go_ahead"] is False
    assert panel["selection"]["recommended_vendor_code"] == w.vendors[1].vendor_code
    await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None)
    panel = (await V.ticket_detail(session, w.ticket))["rfq"]
    assert panel["status"] == "closed" and panel["selection"]["chosen_vendor_code"] == w.vendors[1].vendor_code
    mine = next(t for t in await V.my_tickets(session, w.employee) if t["ticket_number"] == w.ticket.ticket_number)
    text = str(mine)
    assert "selection" not in mine and not any(v.vendor_code in text or v.name in text for v in w.vendors)
    assert "150000" not in text and "1,50,000" not in text


def test_settings_defaults():
    s = get_settings()
    assert s.rfq_finalise_hours == 48 and s.reapproval_pct == Decimal("10")
