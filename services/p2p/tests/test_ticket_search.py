"""U1 (owner decisions 28 Nov): the ticket search (number= on GET /tickets, /my/tickets, /approvals) and the
"attention" flags on GET /tickets items for the agent's Home page. Read only; every test rolls back."""
import pytest
from sqlalchemy import select

from app.models import PurchaseOrder, Quote, Rfq, RfqVendor
from app.tickets import views as V
from tests.purchase_data import make_agent, make_world, only_these_agents
from tests.test_approval_api import api  # noqa: F401  (the api fixture)
from tests.test_purchase_api import raise_rt


def test_numbers_are_normalised():
    for typed in ("RT0002534", "rt2534", "2534", " Rt 0002534 ", "0002534"):
        assert V.normalise_number(typed) == "RT0002534", typed
    assert V.normalise_number("pt12") == "PT0000012"
    for bad in ("", "  ", "RT", "abc", "RT-2534", "12345678", "2534x", "XX2534", None):
        assert V.normalise_number(bad) is None, bad


@pytest.mark.asyncio
async def test_number_filter_on_my_tickets_stays_inside_the_requesters_own(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    number = (await raise_rt(api, w))["ticket_number"]
    short = str(int(number[2:]))                                          # "2534"
    for typed in (number, number.lower(), short):
        found = (await api("employee", user_id=w.employee).get(f"/my/tickets?number={typed}")).json()["tickets"]
        assert [t["ticket_number"] for t in found] == [number], typed
    # someone else's ticket: an empty list, the same as a number that does not exist
    other = api("employee", user_id=identity.add("someone.else@company.com"))
    assert (await other.get(f"/my/tickets?number={number}")).json()["tickets"] == []
    for bad in ("hello", "RT99999999", "%20"):
        r = await api("employee", user_id=w.employee).get(f"/my/tickets?number={bad}")
        assert r.status_code == 200 and r.json()["tickets"] == [], bad


@pytest.mark.asyncio
async def test_number_filter_on_approvals_stays_inside_the_partners_own(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    number = (await raise_rt(api, w))["ticket_number"]
    await raise_rt(api, w)                                                # a second pending approval
    mine = (await api("partner", user_id=w.partner).get(f"/approvals?number={number.lower()}")).json()["approvals"]
    assert [a["ticket_number"] for a in mine] == [number]
    assert (await api("partner", user_id=w.partner).get(f"/approvals?state=decided&number={number}")) \
        .json()["approvals"] == []                                        # the state still applies
    other = api("partner", user_id=identity.add("p3@company.com"))
    assert (await other.get(f"/approvals?number={number}")).json()["approvals"] == []
    r = await api("partner", user_id=w.partner).get("/approvals?number=not-a-number")
    assert r.status_code == 200 and r.json()["approvals"] == []


@pytest.mark.asyncio
async def test_number_filter_on_tickets_keeps_the_staff_scope(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    number = (await raise_rt(api, w))["ticket_number"]
    found = (await api("finance_support_agent").get(f"/tickets?number={number[2:]}")).json()["tickets"]
    assert [t["ticket_number"] for t in found] == [number]
    # procurement never sees a catalogue RT, so the search finds nothing (same as "does not exist")
    assert (await api("procurement").get(f"/tickets?number={number}")).json()["tickets"] == []
    r = await api("finance_support_agent").get("/tickets?number=zzz")
    assert r.status_code == 200 and r.json()["tickets"] == []
    assert (await api("employee").get(f"/tickets?number={number}")).status_code == 403   # roles as today


@pytest.mark.asyncio
async def test_number_search_also_finds_a_closed_ticket(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    await make_agent(session, identity)
    w = await make_world(session, identity)
    number = (await raise_rt(api, w))["ticket_number"]
    r = await api("partner", user_id=w.partner).post(f"/approvals/{number}/reject", json={"reason": "Not now"})
    assert r.json()["ticket_status"] == "closed"
    agent = api("finance_support_agent")
    assert number not in {t["ticket_number"] for t in (await agent.get("/tickets")).json()["tickets"]}
    assert [t["ticket_number"] for t in (await agent.get(f"/tickets?number={number}")).json()["tickets"]] == [number]


# ---------------------------------------------------------------- attention flags (Q4)
async def flags_of(session, ticket) -> list[str]:
    return (await V.attention(session, [ticket])).get(ticket.id, [])


@pytest.mark.asyncio
async def test_attention_recommended_and_quote_needs_review(session, identity, tmp_path, monkeypatch):
    from tests.test_finalise import build, recommended_world
    w = await build(session, identity, tmp_path, monkeypatch)
    assert await flags_of(session, w.ticket) == []
    await recommended_world(session, identity, w)
    assert await flags_of(session, w.ticket) == ["recommended"]
    quote = await session.scalar(select(Quote).join(RfqVendor, RfqVendor.id == Quote.rfq_vendor_id)
                                 .join(Rfq, Rfq.id == RfqVendor.rfq_id)
                                 .where(Rfq.ticket_id == w.ticket.id, Quote.is_current.is_(True)).limit(1))
    quote.status = "needs_review"
    await session.flush()
    assert await flags_of(session, w.ticket) == ["recommended", "quote_needs_review"]
    listed = next(t for t in await V.list_tickets(session, ticket_type=None, status=None, agent_id=None,
                                                  include_closed=False, number=w.ticket.ticket_number))
    assert listed["attention"] == ["recommended", "quote_needs_review"]     # the GET /tickets item


@pytest.mark.asyncio
async def test_attention_po_date_needs_review_and_closed_tickets_have_none(session, identity, tmp_path, monkeypatch):
    from tests.test_po_replies import po_world
    w = await po_world(session, identity, tmp_path, monkeypatch)
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == w.ticket.id))
    po.delivery_date_status = "needs_review"
    await session.flush()
    assert await flags_of(session, w.ticket) == ["po_date_needs_review"]
    w.ticket.status = "closed"
    await session.flush()
    assert await flags_of(session, w.ticket) == []


@pytest.mark.asyncio
async def test_attention_po_on_hold(session, identity, tmp_path, monkeypatch):
    from app.models import Selection
    from tests.test_finalise import build, recommended_world
    w = await build(session, identity, tmp_path, monkeypatch)
    await recommended_world(session, identity, w)
    s = await session.scalar(select(Selection).join(Rfq, Rfq.id == Selection.rfq_id)
                             .where(Rfq.ticket_id == w.ticket.id))
    s.status, s.chosen_quote_id, s.po_hold_reason = "po_on_hold", s.recommended_quote_id, "vendor_inactive"
    await session.flush()
    assert await flags_of(session, w.ticket) == ["po_on_hold"]
    assert await V.attention(session, []) == {}
