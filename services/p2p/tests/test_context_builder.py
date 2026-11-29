"""P4.2 context builder (docs/P2P_DESIGN.md section 10, "Context builder"): vendor history, past mismatches, last paid
prices and the decision history. Read only; every test rolls back and leaves nothing in the dev database."""
import pytest
from sqlalchemy import select, text

from app.context import builder as B
from app.models import MatchResult, Vendor, VendorRating
from tests.payment_data import fresh, pay, ready_world


async def vendor_of(session, w) -> Vendor:
    return await session.scalar(select(Vendor).where(Vendor.id == w.vendor.id).execution_options(
        populate_existing=True))


@pytest.mark.asyncio
async def test_history_equals_the_stored_rating_inputs(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    before = (await B.vendor_history(session, [await vendor_of(session, w)]))[w.vendor.vendor_code]
    assert before["paid_orders"] == 0 and before["rating"] is None        # nothing paid yet
    await pay(session, w)
    vendor = await vendor_of(session, w)
    history = (await B.vendor_history(session, [vendor]))[vendor.vendor_code]
    [row] = (await session.scalars(select(VendorRating).where(VendorRating.vendor_id == vendor.id))).all()
    assert (history["paid_orders"], history["on_time"], history["first_match_passed"], history["exceptions"]) == \
        (row.orders, row.on_time, row.first_pass, row.exceptions) == (1, 1, 1, 0)
    assert history["rating"] == "5.0" and history["mismatches_6m"] == 0


@pytest.mark.asyncio
async def test_a_failed_match_counts_for_6_months_only(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch, passed=False)   # match failed, agent closed it
    vendor = await vendor_of(session, w)
    history = (await B.vendor_history(session, [vendor]))[vendor.vendor_code]
    assert history["mismatches_6m"] == 1 and history["last_mismatch_at"] is not None
    # the ticket's own mismatch is left out when that ticket's page asks (it is in the Match panel already)
    own = await B.mismatches(session, [vendor.id], exclude_ticket=w.rt.id)
    assert own[vendor.id]["count"] == 0
    # 7 months ago -> no longer counted
    await session.execute(text("UPDATE match_results SET created_at = created_at - interval '7 months' "
                               "WHERE ticket_id = :t"), {"t": w.rt.id})
    history = (await B.vendor_history(session, [vendor]))[vendor.vendor_code]
    assert history["mismatches_6m"] == 0 and history["last_mismatch_at"] is None
    assert await session.scalar(select(MatchResult.id).where(MatchResult.ticket_id == w.rt.id)) is not None


@pytest.mark.asyncio
async def test_last_paid_price_comes_only_from_paid_orders(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    assert await B.last_paid_prices(session, w.item.id) == []              # a PO alone is not a paid order
    await pay(session, w)
    [last] = await B.last_paid_prices(session, w.item.id)
    assert last == {"unit_price": "75000.00", "vendor_code": w.vendor.vendor_code,
                    "paid_on": last["paid_on"]} and last["paid_on"]
    assert await B.last_paid_prices(session, None) == []                   # not in the catalogue: no history


@pytest.mark.asyncio
async def test_decision_history_of_the_rt_and_its_ft(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w)
    names = await B.people_names(identity)
    rt_rows = await B.decision_history(session, await fresh(session, w.rt), names)
    kinds = [r["kind"] for r in rt_rows]
    # the FT's payment trace is in the RT's history too (one test transaction: every created_at is the same now(),
    # so only "newest first" as a sort is checked, not positions)
    for kind in ("payment_recorded", "partner_decision", "quote_recommended", "quote_finalised", "match_result",
                 "ticket_assigned"):
        assert kind in kinds
    times = [r["at"] for r in rt_rows]
    assert times == sorted(times, reverse=True)
    paid = next(r for r in rt_rows if r["kind"] == "payment_recorded")
    agent_name = identity.people[w.agent]["full_name"]
    assert paid["who"] == agent_name and paid["by_type"] == "person"
    assert paid["what"].startswith("Payment recorded: Rs 1,77,000 paid on") and "UTR" not in paid["what"]
    assert next(r for r in rt_rows if r["kind"] == "match_result")["who"] == "Bot"
    assert next(r for r in rt_rows if r["kind"] == "partner_decision")["what"] == "Partner approved"
    # the FT shows the same family of decisions
    ft_rows = await B.decision_history(session, await fresh(session, w.ft), names)
    assert sorted(r["kind"] for r in ft_rows) == sorted(kinds)


@pytest.mark.asyncio
async def test_names_fall_back_when_identity_is_down(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w)
    identity.down = True
    names = await B.people_names(identity)
    assert names == {}
    rows = await B.decision_history(session, await fresh(session, w.rt), names)
    assert next(r for r in rows if r["kind"] == "payment_recorded")["who"] == "A person (name not available)"
    assert next(r for r in rows if r["kind"] == "match_result")["who"] == "Bot"


@pytest.mark.asyncio
async def test_ticket_context_for_the_rt(session, identity, tmp_path, monkeypatch):
    w = await ready_world(session, identity, tmp_path, monkeypatch)
    await pay(session, w)
    rt = await fresh(session, w.rt)
    detail = {"rfq": {"vendors": [{"vendor_code": v.vendor_code} for v in w.vendors]}}
    context, decisions = await B.ticket_context(session, rt, detail, identity)
    assert set(context["vendors"]) == {v.vendor_code for v in w.vendors}
    assert context["vendors"][w.vendor.vendor_code]["paid_orders"] == 1
    assert context["vendor_warning"] is None                               # no past mismatches
    assert context["last_paid"][0]["unit_price"] == "75000.00"
    assert "payment_recorded" in [d["kind"] for d in decisions]
    # an EX or PT gets no decisions panel; FT gets decisions but no vendor context
    context, decisions = await B.ticket_context(session, await fresh(session, w.ft), {}, identity)
    assert context is None and decisions


@pytest.mark.asyncio
async def test_the_delivery_warning_names_other_requests_mismatches(session, identity, tmp_path, monkeypatch):
    """A second request to the same vendor gets the warning from the first one's failed match."""
    first = await ready_world(session, identity, tmp_path, monkeypatch, passed=False)
    vendor = await vendor_of(session, first)
    # the first RT's own page has no warning (its own mismatch is in its Match panel already)
    context, _ = await B.ticket_context(session, await fresh(session, first.rt), {}, identity)
    assert context["vendor_warning"] is None
    # a second request whose PO goes to the same vendor gets the warning
    second = await ready_world(session, identity, tmp_path, monkeypatch)
    second.po.vendor_id = vendor.id
    await session.flush()
    context, _ = await B.ticket_context(session, await fresh(session, second.rt), {}, identity)
    warning = context["vendor_warning"]
    assert warning["vendor_code"] == vendor.vendor_code and warning["mismatches_6m"] == 1 and warning["months"] == 6
    assert warning["last_mismatch_at"] is not None


def test_decision_lines_use_indian_amounts_and_dates():
    """C1: "Rs 1,67,000" and "29 Nov 2026" (no raw decimals, no ISO dates)."""
    text = B.what_text("payment_recorded", {}, {"paid": "167000.00", "paid_on": "2026-11-29"}, {})
    assert text == "Payment recorded: Rs 1,67,000 paid on 29 Nov 2026"
    assert B.what_text("estimate_shown", {"estimate_total": "80000.5"}, {}, {}) ==         "Estimate shown: Rs 80,000.50 (excl. GST)"
    assert B.what_text("penalty_waived", {}, {"waived": None}, {}) == "Late-delivery penalty waived: an amount"
