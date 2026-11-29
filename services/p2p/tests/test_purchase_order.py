"""P2.4: the purchase order, stage 8 part 1 (docs/P2P_DESIGN.md sections 3, 4 stage 8, 12, 13; owner decisions
28 Nov). Supervisor called directly, plus the routes. Test world (test_finalise.build): 2 units, the partner approved
Rs 1,60,000; company details and the default penalty terms (0.5% per day, max 10%, 2 grace days) are set."""
import io
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pypdf
import pytest
from sqlalchemy import select, text

from app.api import tickets as TICKETS_API
from app.documents import po_pdf
from app.filestore.object_store import LocalFolderStore
from app.masterdata import fields as F
from app.masterdata import service as S
from app.models import (Budget, EmailAttachment, PenaltyTerms, PoCounter, PoLine, PurchaseOrder, Reminder,
                        Requisition, Selection)
from app.supervisor import finalise as FIN
from app.supervisor import purchase_order as PO
from app.tickets import views as V
from app.tools.errors import PurchaseError
from tests.po_data import set_default_terms, set_po_company
from tests.purchase_data import events, make_agent, tag
from tests.test_approval_api import api  # noqa: F401  (fixture)
from tests.test_finalise import answer, build, quote, recommended_world
from tests.test_rfq import mails, notes, raise_and_approve

IST = timezone(timedelta(hours=5, minutes=30))


async def finalised(session, identity, w, *, units=(78000, 75000)):
    """Two quotes and one decline; the agent finalises the recommended (cheaper) one: Rs 1,50,000 excl. GST."""
    _, best = await recommended_world(session, identity, w, units)
    return await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, best, None)


async def po_of(session, ticket) -> PurchaseOrder | None:
    return await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id)
                                .execution_options(populate_existing=True))


async def sel(session, w) -> Selection:
    return await session.scalar(select(Selection).where(Selection.rfq_id == w.rfq.id)
                                .execution_options(populate_existing=True))


def pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)


@pytest.fixture
def fmt():
    """A PO number format of its own, so the counter starts at 1 in every test."""
    return f"T{tag()}/{{FY}}/{{SEQ:5}}"


# ---------------------------------------------------------------- the PO is raised at once
@pytest.mark.asyncio
async def test_finalise_raises_the_po_commits_the_budget_and_emails_the_vendor(session, identity, tmp_path,
                                                                                monkeypatch, fmt):
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    committed_before = w.budget.committed
    done = await finalised(session, identity, w)
    assert done["action"] == "po_raised" and done["ticket_status"] == "in_progress"        # Q6: stays in progress

    po = await po_of(session, w.ticket)
    today = PO.india_date(datetime.now(timezone.utc))
    assert po.po_number == F.po_number(fmt, 1, today)
    assert (po.amount_excl_gst, po.gst_amount, po.total_incl_gst) == (Decimal("150000.00"), Decimal("27000.00"),
                                                                     Decimal("177000.00"))
    assert po.deliver_by == today + timedelta(days=7) and po.requested_by == date.today() + timedelta(days=20)   # Q2
    assert (po.penalty_pct_per_day, po.max_penalty_pct, po.grace_days, po.penalty_source) == \
        (Decimal("0.50"), Decimal("10.00"), 2, "default")
    assert po.company["legal_name"] == "Test Co Pvt Ltd" and po.vendor["vendor_code"] == w.vendors[1].vendor_code
    line = await session.scalar(select(PoLine).where(PoLine.po_id == po.id))
    assert (line.quantity, line.unit_price, line.gst_percent) == (Decimal("2.000"), Decimal("75000.00"),
                                                                  Decimal("18.00"))
    budget = await session.get(Budget, w.project.id, populate_existing=True)
    assert budget.committed == committed_before + Decimal("150000.00")      # excl. GST moves to committed

    # the email: vendor's quote email, agent in CC, PDF attached, reference in the subject
    mail = (await mails(session, w.ticket, "po_sent"))[0]
    vendor = w.vendors[1]
    assert mail.to_addresses == [vendor.quote_email] and mail.cc_user_ids == [w.agent]
    assert mail.subject == f"Purchase order {po.po_number} / {w.ticket.ticket_number}"
    assert f'"{po.po_number} / {w.ticket.ticket_number}"' in mail.body and "confirm the delivery date" in mail.body
    attachment = await session.scalar(select(EmailAttachment).where(EmailAttachment.email_id == mail.id))
    assert attachment.sha256 == po.pdf_sha256 and attachment.stored and attachment.storage_key == po.pdf_storage_key
    stored = await LocalFolderStore(tmp_path).get(po.pdf_storage_key)
    assert stored.startswith(b"%PDF-") and len(stored) == po.pdf_size_bytes

    # notes, selection, timers, events
    customer = (await notes(session, w.ticket, "customer"))[-1].body
    assert customer == (f"The purchase order for your request {w.ticket.ticket_number} has been raised; please wait "
                        "for delivery.")
    work = [n.body for n in await notes(session, w.ticket, "work")]
    assert any(t.startswith(f"Purchase order {po.po_number} raised and emailed to") for t in work)
    s = await sel(session, w)
    assert s.status == "po_raised" and s.po_hold_reason is None
    due = (await session.scalars(select(Reminder).where(Reminder.ticket_id == w.ticket.id,
                                                        Reminder.status == "due").order_by(Reminder.due_at))).all()
    # quote_validity stopped; P2.5: the PO's 24 h vendor reminder and 48 h agent alert are due
    assert [(r.kind, r.po_id) for r in due] == [("po_vendor_reminder", po.id), ("po_agent_alert", po.id)]
    event = (await events(session, "p2p.po_raised", ticket_number=w.ticket.ticket_number))[0]
    assert event["po_number"] == po.po_number and event["committed_after"] == str(budget.committed)
    assert "@" not in str(event)
    sent = (await events(session, "p2p.email_sent", kind="po_sent"))[-1]
    assert sent["attachment_sha256"] == [po.pdf_sha256] and sent["vendor_code"] == vendor.vendor_code

    # raising again returns the same PO (rule 12)
    req = await session.get(Requisition, w.rfq.requisition_id)
    assert await PO.raise_po(session, identity, s, w.ticket, req, datetime.now(timezone.utc)) == "po_raised"
    assert len(await mails(session, w.ticket, "po_sent")) == 1


@pytest.mark.asyncio
async def test_the_pdf_holds_every_field_and_no_bank_details(session, identity, tmp_path, monkeypatch, fmt):
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    vendor = w.vendors[1]
    vendor.address, vendor.gstin = "Andheri East, Mumbai 400069", "27ABCDE1234F1Z5"
    await finalised(session, identity, w)
    po = await po_of(session, w.ticket)
    text = pdf_text(await LocalFolderStore(tmp_path).get(po.pdf_storage_key))
    flat = " ".join(text.split())
    for expected in ("Test Co Pvt Ltd", "GSTIN: 27AAACT1234A1Z5", "Tower B, 5th floor, Baner Road, Pune 411045",
                     w.ticket.ticket_number, po.po_number, po_pdf.day(po.po_date), vendor.name, vendor.vendor_code,
                     "Andheri East, Mumbai 400069", "GSTIN: 27ABCDE1234F1Z5", w.item.item_code, "2 each",
                     "75,000.00", "18", "INR 1,50,000.00", "INR 27,000.00", "INR 1,77,000.00",
                     "Payment terms: 30 days after invoice", f"Deliver by {po_pdf.day(po.deliver_by)}",
                     f"Requested by {po_pdf.day(po.requested_by)}",
                     "0.5% of the invoiced value (excluding GST)",          # P4.1 D1: the invoice taxable value
                     "maximum of 10% of the invoiced value", "plus 2 grace days",
                     f"counted from {po_pdf.day(po.deliver_by + timedelta(days=3))}",     # Q3: day after + grace
                     "company standard terms"):
        assert expected in flat, expected
    req_location = (await V.ticket_detail(session, w.ticket))["delivery_location"]
    assert " ".join(req_location.split()) in flat
    assert "IFSC" not in flat and "account no" not in flat.lower()          # no vendor bank details


@pytest.mark.asyncio
async def test_a_vendor_override_wins_over_the_company_default(session, identity, tmp_path, monkeypatch, fmt):
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    session.add(PenaltyTerms(vendor_id=w.vendors[1].id, penalty_pct_per_day=Decimal("1.00"),
                             max_penalty_pct=Decimal("5.00"), grace_days=0, status="active"))
    await session.flush()
    await finalised(session, identity, w)
    po = await po_of(session, w.ticket)
    assert (po.penalty_pct_per_day, po.max_penalty_pct, po.grace_days, po.penalty_source) == \
        (Decimal("1.00"), Decimal("5.00"), 0, "vendor")
    flat = " ".join(pdf_text(await LocalFolderStore(tmp_path).get(po.pdf_storage_key)).split())
    assert "terms agreed with this vendor" in flat and "grace" not in flat
    assert f"counted from {po_pdf.day(po.deliver_by + timedelta(days=1))}" in flat


# ---------------------------------------------------------------- holds and "Raise PO again"
@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["company_details_missing", "penalty_terms_missing", "vendor_inactive",
                                    "no_quote_email"])
async def test_holds_then_raise_po_again(session, identity, tmp_path, monkeypatch, fmt, reason):
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    vendor = w.vendors[1]
    if reason == "company_details_missing":
        await set_po_company(session, po_number_format=fmt, gstin="")
    elif reason == "penalty_terms_missing":          # no default row yet (the default can never be inactive)
        real = S.terms_for_vendor

        async def none_yet(session_, vendor_id):
            return None
        monkeypatch.setattr(S, "terms_for_vendor", none_yet)
    await recommended_world(session, identity, w)
    if reason == "vendor_inactive":
        vendor.status = "inactive"
    elif reason == "no_quote_email":
        vendor.quote_email = None
    committed = w.budget.committed
    s_before = await sel(session, w)
    done = await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, s_before.recommended_quote_id, None)
    assert done["action"] == "po_on_hold"
    s = await sel(session, w)
    assert (s.status, s.po_hold_reason) == ("po_on_hold", reason)
    assert await po_of(session, w.ticket) is None and w.budget.committed == committed     # nothing committed
    assert "Raise PO again" in (await notes(session, w.ticket, "work"))[-1].body
    assert len(await mails(session, w.ticket, "po_on_hold")) == 1
    customer = (await notes(session, w.ticket, "customer"))[-1].body
    assert customer.startswith("A vendor is selected for your request")    # the requester waits, no reason shown
    assert (await events(session, "p2p.po_on_hold", ticket_number=w.ticket.ticket_number))[0]["reason"] == reason

    # the same problem again: only the audit event, no second note or email
    again = await PO.retry(session, identity, w.agent, w.ticket.ticket_number)
    assert again["action"] == "po_on_hold" and len(await mails(session, w.ticket, "po_on_hold")) == 1
    with pytest.raises(PurchaseError) as error:                    # assigned agent only (Q7)
        await PO.retry(session, identity, await make_agent(session, identity), w.ticket.ticket_number)
    assert error.value.code == "not_assigned_agent"

    # fixed -> Raise PO again raises it
    await set_po_company(session, po_number_format=fmt)
    if reason == "penalty_terms_missing":
        monkeypatch.setattr(S, "terms_for_vendor", real)
    await set_default_terms(session)
    vendor.status, vendor.quote_email = "active", f"q.{vendor.vendor_code.lower()}@vendor.example"
    done = await PO.retry(session, identity, w.agent, w.ticket.ticket_number)
    assert done["action"] == "po_raised" and done["po_number"].endswith("/00001")
    assert (await sel(session, w)).po_hold_reason is None
    assert (await PO.retry(session, identity, w.agent, w.ticket.ticket_number))["action"] == "unchanged"


@pytest.mark.asyncio
async def test_an_expired_quote_starts_fresh_quotes(session, identity, tmp_path, monkeypatch, fmt):
    """P2.5 (Q7): at PO time an expired quote no longer holds the PO: RFQ round 2 starts at once."""
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    await recommended_world(session, identity, w)
    w.vendors[1].quote_email = None                                 # first hold for another reason
    s = await sel(session, w)
    await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, s.recommended_quote_id, None)
    w.vendors[1].quote_email = "q@vendor.example"
    s = await sel(session, w)
    later = s.quote_expires_at + timedelta(hours=1)
    done = await PO.retry(session, identity, w.agent, w.ticket.ticket_number, now=later)
    assert done["action"] == "fresh_rfq"
    assert (await session.get(Selection, s.id, populate_existing=True)).status == "superseded"
    assert await po_of(session, w.ticket) is None


@pytest.mark.asyncio
async def test_retry_refused_when_nothing_waits(session, identity, tmp_path, monkeypatch):
    w = await build(session, identity, tmp_path, monkeypatch)
    with pytest.raises(PurchaseError) as error:
        await PO.retry(session, identity, w.agent, w.ticket.ticket_number)
    assert error.value.code == "po_not_due"


# ---------------------------------------------------------------- budget: lock, committed, every open PO
@pytest.mark.asyncio
async def test_a_second_po_on_the_same_project_counts_the_first(session, identity, tmp_path, monkeypatch, fmt):
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    w.budget.amount, w.budget.spent, w.budget.committed = Decimal("400000"), Decimal("0"), Decimal("0")
    await finalised(session, identity, w)                            # first PO: 1,50,000 committed
    first = w.ticket
    w.ticket, w.rfq = await raise_and_approve(session, identity, w,
                                              need_by=(date.today() + timedelta(days=20)).isoformat())
    w.budget.amount = Decimal("250000")                              # 1,00,000 left; the second needs 1,50,000
    done = await finalised(session, identity, w)
    assert done["action"] == "on_hold_budget"
    assert await po_of(session, w.ticket) is None and (await po_of(session, first)) is not None
    budget = await session.get(Budget, w.project.id, populate_existing=True)
    assert budget.committed == Decimal("150000.00")

    # a ticket that reached ready_for_po before this batch: Raise PO again checks the budget under the lock
    s = await sel(session, w)
    s.status = "ready_for_po"
    assert (await PO.retry(session, identity, w.agent, w.ticket.ticket_number))["action"] == "on_hold_budget"
    budget.amount = Decimal("300000")
    assert (await FIN.budget_recheck(session, identity, w.agent, w.ticket.ticket_number))["action"] == "po_raised"
    assert (await session.get(Budget, w.project.id, populate_existing=True)).committed == Decimal("300000.00")
    numbers = sorted([(await po_of(session, first)).po_number, (await po_of(session, w.ticket)).po_number])
    assert [n[-5:] for n in numbers] == ["00001", "00002"]           # gapless


@pytest.mark.asyncio
async def test_two_transactions_on_one_project_wait_for_the_budget_lock():
    """Two separate connections (two real transactions) on the same budget row. A locks it and takes everything
    that is left; B, at the same time, must WAIT at the lock (it can never read the old 'available' while A is
    open). When A ends, B continues and reads the row as A left it. Both transactions are rolled back, so the dev
    database is never changed (CLAUDE.md test rule)."""
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.models import Project
    from app.settings import get_settings

    engine = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    try:
        async with engine.connect() as conn_a, engine.connect() as conn_b:
            tx_a, tx_b = await conn_a.begin(), await conn_b.begin()
            a, b = AsyncSession(bind=conn_a), AsyncSession(bind=conn_b)
            row = await a.scalar(select(Budget).order_by(Budget.project_id).limit(1))
            if row is None:
                pytest.skip("no budget row in the database")
            project_a = await a.get(Project, row.project_id)
            budget_a, first = await PO.lock_budget(a, project_a, Decimal("0.01"))   # A holds the lock now
            budget_a.committed += max(first.available, Decimal("0"))                # A takes what is left
            await a.flush()

            project_b = await b.get(Project, row.project_id)
            waiting = asyncio.create_task(PO.lock_budget(b, project_b, Decimal("0.01")))
            await asyncio.sleep(1.0)
            assert not waiting.done()                    # B waits for A's lock: no stale read is possible

            await tx_a.rollback()                         # A ends (a commit would end it the same way)
            _, second = await asyncio.wait_for(waiting, timeout=10)
            assert second.available == first.available  # B read the row only after A ended
            await tx_b.rollback()
            await a.close()
            await b.close()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_data_admin_cannot_set_the_budget_below_spent_plus_committed(api, session, identity, tmp_path,  # noqa: F811
                                                                         monkeypatch, fmt):
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    w.budget.spent = Decimal("10000")
    await finalised(session, identity, w)                           # committed 1,50,000
    code = w.project.project_code
    r = await api("data_admin").put(f"/master/projects/{code}/budget", json={"amount": "159999.99"})
    assert r.status_code == 422 and r.json()["code"] == "budget_below_used"
    assert r.json()["details"]["minimum"] == "160000.00"
    r = await api("data_admin").put(f"/master/projects/{code}/budget", json={"amount": "160000"})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- the PO total against the quote's total
@pytest.mark.asyncio
@pytest.mark.parametrize("off, noted", [(Decimal("300"), True), (Decimal("1"), False)])
async def test_po_total_differs_from_the_quote_total(session, identity, tmp_path, monkeypatch, fmt, off, noted):
    """Owner addition 2: more than Rs 1 apart -> a work note with both values; the PO is never held for it."""
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt)
    text, facts = quote(75000)
    total = Decimal(facts["total"]) + off                          # 1,77,300 or 1,77,001 (within the quote check)
    text = text.replace(facts["total"], str(total))
    facts["total"] = str(total)
    from tests.quote_data import FakeChat, now_plus, reader, reply
    from app.supervisor import approval as A
    result = await reply(session, w, w.ticket, w.vendors[0], text)
    await A.run_due(session, now=now_plus(), identity=identity, quote_reader=reader(FakeChat(facts)))
    for v in w.vendors[1:]:
        await answer(session, identity, w, v)
    done = await FIN.finalise(session, identity, w.agent, w.ticket.ticket_number, uuid.UUID(result["quote_id"]), None)
    assert done["action"] == "po_raised"
    po = await po_of(session, w.ticket)
    assert po.total_incl_gst == Decimal("177000.00") and po.quote_total == total
    found = [n.body for n in await notes(session, w.ticket, "work") if "differs from the vendor's quoted total" in n.body]
    assert bool(found) is noted
    if noted:
        assert "₹1,77,000" in found[0] and "₹1,77,300" in found[0]


# ---------------------------------------------------------------- PO numbers (gapless counter per FY)
@pytest.mark.asyncio
async def test_the_counter_restarts_on_1_april_and_has_no_gaps(session):
    fmt = f"Z{tag()}/{{FY}}/{{SEQ:5}}"
    march, april = date(2027, 3, 31), date(2027, 4, 1)
    assert await PO.next_number(session, fmt, march) == fmt.split("/")[0] + "/2026-27/00001"
    assert await PO.next_number(session, fmt, march) == fmt.split("/")[0] + "/2026-27/00002"
    assert await PO.next_number(session, fmt, april) == fmt.split("/")[0] + "/2027-28/00001"
    # a rolled-back PO gives its number back
    async with session.begin_nested() as nested:
        assert (await PO.next_number(session, fmt, april)).endswith("/00002")
        await nested.rollback()
    assert (await PO.next_number(session, fmt, april)).endswith("/00002")
    rows = (await session.scalars(select(PoCounter).where(PoCounter.prefix.like(fmt.split("/")[0] + "/%")))).all()
    assert sorted((r.prefix.split("/")[1], r.last_seq) for r in rows) == [("2026-27", 2), ("2027-28", 2)]


@pytest.mark.asyncio
async def test_formats_without_a_financial_year(session):
    plain = f"Y{tag()}-{{SEQ:4}}"
    assert await PO.next_number(session, plain, date(2027, 3, 31)) == plain.split("-")[0] + "-0001"
    assert await PO.next_number(session, plain, date(2027, 4, 1)) == plain.split("-")[0] + "-0002"   # never restarts
    monthly = f"M{tag()}/{{YYYY}}{{MM}}/{{SEQ:3}}"
    assert (await PO.next_number(session, monthly, date(2027, 4, 30))).endswith("/202704/001")
    assert (await PO.next_number(session, monthly, date(2027, 5, 1))).endswith("/202705/001")


def test_the_po_date_is_the_date_in_india():
    assert PO.india_date(datetime(2027, 3, 31, 19, 0, tzinfo=timezone.utc)) == date(2027, 4, 1)
    assert F.financial_year(PO.india_date(datetime(2027, 3, 31, 18, 29, tzinfo=timezone.utc))) == "2026-27"
    assert F.po_prefix("PO/{FY}/{SEQ:5}", date(2027, 4, 1)) == "PO/2027-28/"


def test_penalty_start_and_amount_text():
    assert po_pdf.penalty_start(date(2026, 12, 5), 2) == date(2026, 12, 8)
    assert po_pdf.penalty_start(date(2026, 12, 5), 0) == date(2026, 12, 6)
    assert po_pdf.money(Decimal("12345678.5")) == "INR 1,23,45,678.50"
    assert PO.amounts(Decimal("75000"), Decimal("2"), Decimal("18")) == (Decimal("150000.00"), Decimal("27000.00"),
                                                                         Decimal("177000.00"))


@pytest.mark.asyncio
async def test_migration_rules_on_selections(session):
    """p0010: po_on_hold needs a reason (and only it has one); 'closed' no longer needs a chosen quote."""
    rows = dict((await session.execute(text(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'selections'::regclass"))).all())
    assert "'po_raised'" in rows["selections_status_check"] and "'po_on_hold'" in rows["selections_status_check"]
    assert "'closed'" in rows["selections_check"] and "po_hold_reason" in rows["selections_po_hold_check"]


# ---------------------------------------------------------------- routes and who sees what
@pytest.mark.asyncio
async def test_po_panel_and_pdf_for_finance_agents_only(api, session, identity, tmp_path, monkeypatch, fmt):  # noqa: F811
    w = await build(session, identity, tmp_path, monkeypatch)
    monkeypatch.setattr(TICKETS_API, "get_store", lambda: LocalFolderStore(tmp_path))
    await set_po_company(session, po_number_format=fmt)
    await finalised(session, identity, w)
    number = w.ticket.ticket_number
    po = await po_of(session, w.ticket)

    panel = (await api("finance_support_agent", user_id=w.agent).get(f"/tickets/{number}")).json()["po"]
    assert panel["state"] == "raised" and panel["po_number"] == po.po_number
    assert panel["vendor_code"] == w.vendors[1].vendor_code and panel["total_incl_gst"] == "177000.00"
    r = await api("finance_support_agent").get(f"/tickets/{number}/po/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF-")
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    for roles in (("procurement",), ("employee",), ("data_admin",)):
        assert (await api(*roles).get(f"/tickets/{number}/po/pdf")).status_code == 403
    assert (await api("procurement").get(f"/tickets/{number}")).status_code == 404   # not a procurement ticket
    r = await api("finance_support_agent", user_id=w.agent).post(f"/tickets/{number}/po/retry")
    assert r.status_code == 200 and r.json()["action"] == "unchanged"

    mine = next(t for t in (await api("employee", user_id=w.employee).get("/my/tickets")).json()["tickets"]
                if t["ticket_number"] == number)
    text = str(mine)
    assert "po" not in mine and po.po_number not in text and "177000" not in text
    assert mine["customer_notes"][-1]["body"].startswith("The purchase order for your request")


@pytest.mark.asyncio
async def test_po_panel_shows_a_hold(api, session, identity, tmp_path, monkeypatch, fmt):  # noqa: F811
    w = await build(session, identity, tmp_path, monkeypatch)
    await set_po_company(session, po_number_format=fmt, legal_name="")
    await finalised(session, identity, w)
    panel = (await api("finance_support_agent", user_id=w.agent).get(f"/tickets/{w.ticket.ticket_number}")).json()["po"]
    assert panel == {"state": "on_hold", "po_number": None, "hold_reason": "company_details_missing",
                     "hold_label": "Company details are missing", "can_retry": True}
