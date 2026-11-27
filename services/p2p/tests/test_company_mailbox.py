"""P1.3c: company details, PO number format ({FY} = Indian financial year) and the P2P mailbox
(docs/P2P_DESIGN.md section 3). Real PostgreSQL in a rolled-back transaction."""
from datetime import date

import pytest
from sqlalchemy import func, select

from app.masterdata import fields as F
from app.masterdata import settings_data as C
from app.models import OutboxEvent, Setting
from tests.test_master_api import api  # noqa: F401  (fixture)

GSTIN = "27ABCDE1234F1Z5"


def company(**changes) -> dict:
    body = {"legal_name": "FinanceFlow Pvt Ltd", "gstin": GSTIN, "billing_address": "1 MG Road, Pune",
            "delivery_addresses": [{"label": "Pune office", "address": "1 MG Road, Pune"},
                                   {"label": "Mumbai office", "address": "5 BKC, Mumbai"}],
            "po_number_format": "PO/{FY}/{SEQ:5}"}
    return {**body, **changes}


async def fresh(session):
    """Hide saved rows from manual tests. Only inside the test's transaction, which is always rolled back.
    Also remember the newest outbox id, so events() ignores events that manual tests already committed."""
    await session.execute(Setting.__table__.delete().where(Setting.key.in_([C.COMPANY, C.MAILBOX])))
    session.info["outbox_start"] = await session.scalar(select(func.coalesce(func.max(OutboxEvent.id), 0)))


async def events(session, entity):
    rows = (await session.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "p2p.master_data_changed",
                                                            OutboxEvent.id > session.info.get("outbox_start", 0))
                                  .order_by(OutboxEvent.id))).all()
    return [e.payload for e in rows if e.payload["entity"] == entity]


# ---------------------------------------------------------------- PO number format
@pytest.mark.parametrize("on,expected", [
    (date(2026, 3, 31), "2025-26"),    # March still belongs to the year that started last April
    (date(2026, 4, 1), "2026-27"),
    (date(2027, 1, 15), "2026-27"),
    (date(2099, 4, 1), "2099-00"),     # 2099-2100 is written 2099-00
])
def test_financial_year_april_to_march(on, expected):
    assert F.financial_year(on) == expected


def test_po_number():
    assert F.po_number("PO/{FY}/{SEQ:5}", 1, date(2026, 4, 1)) == "PO/2026-27/00001"
    assert F.po_number("PO/{FY}/{SEQ:5}", 1, date(2026, 3, 31)) == "PO/2025-26/00001"
    assert F.po_number("PO-{YYYY}{MM}-{SEQ:4}", 42, date(2026, 11, 24)) == "PO-202611-0042"
    assert F.po_number("{YY}{SEQ:3}", 1234, date(2026, 1, 1)) == "261234"         # never cuts digits


@pytest.mark.parametrize("fmt", ["PO/{FY}", "PO/{SEQ}", "PO/{SEQ:0}", "PO/{SEQ:5}/{SEQ:5}", "PO/{DAY}/{SEQ:5}",
                                 "PO {SEQ:5}", "PO/{FY:2}/{SEQ:5}", "X" * 41 + "{SEQ:5}"])
def test_bad_po_formats(fmt):
    with pytest.raises(ValueError):
        F.po_format(fmt)


# ---------------------------------------------------------------- company details
@pytest.mark.asyncio
async def test_company_create_update_unchanged_and_masked_event(api, session):
    await fresh(session)
    admin = api("data_admin")
    assert (await admin.get("/master/company")).json()["company"] is None

    r = await admin.put("/master/company", json=company(gstin=GSTIN.lower()))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["action"] == "created" and body["company"]["gstin"] == GSTIN
    assert body["company"]["delivery_addresses"][0]["label"] == "Pune office"      # first = default
    assert body["po_number_example"].startswith("PO/") and body["po_number_example"].endswith("/00001")

    assert (await admin.put("/master/company", json=company())).json()["action"] == "unchanged"
    r = await admin.put("/master/company", json=company(legal_name="FinanceFlow India Pvt Ltd"))
    assert r.json()["action"] == "updated"

    found = await events(session, "company")
    assert [e["action"] for e in found] == ["created", "updated"]
    assert found[0]["new"]["gstin"] == "*" * 11 + GSTIN[-4:]                         # masked (section 13)
    assert found[1]["old"] == {"legal_name": "FinanceFlow Pvt Ltd"}
    assert found[1]["new"] == {"legal_name": "FinanceFlow India Pvt Ltd"}
    assert (await admin.get("/master/company")).json()["company"]["legal_name"] == "FinanceFlow India Pvt Ltd"


@pytest.mark.asyncio
async def test_delivery_address_city_is_optional(api, session):
    """P2.1 (owner decision 27 Nov): the city is the only location an RFQ shows to vendors."""
    await fresh(session)
    admin = api("data_admin")
    body = company(delivery_addresses=[{"label": "Pune office", "address": "1 MG Road, Pune", "city": "Pune"},
                                       {"label": "Mumbai office", "address": "5 BKC, Mumbai"}])
    r = await admin.put("/master/company", json=body)
    assert r.status_code == 200, r.text
    saved = r.json()["company"]["delivery_addresses"]
    assert saved[0]["city"] == "Pune" and not saved[1].get("city")
    r = await admin.put("/master/company", json=company(delivery_addresses=[
        {"label": "Pune office", "address": "1 MG Road", "city": "P" * 61}]))
    assert r.status_code == 422
    assert r.json()["details"]["errors"][0]["field"] == "delivery_addresses[1].city"


@pytest.mark.asyncio
async def test_company_default_po_format(api, session):
    await fresh(session)
    body = company()
    del body["po_number_format"]
    r = await api("data_admin").put("/master/company", json=body)
    assert r.json()["company"]["po_number_format"] == "PO/{FY}/{SEQ:5}" == r.json()["po_format_default"]


@pytest.mark.asyncio
async def test_company_errors_all_at_once(api, session):
    await fresh(session)
    r = await api("data_admin").put("/master/company", json=company(
        legal_name="", gstin="BAD", po_number_format="PO/{FY}",
        delivery_addresses=[{"label": "Pune", "address": "x"}, {"label": "pune", "address": "y"},
                            {"label": "Delhi", "address": ""}]))
    assert r.status_code == 422 and r.json()["code"] == "invalid_fields"
    fields = {e["field"] for e in r.json()["details"]["errors"]}
    assert fields == {"legal_name", "gstin", "po_number_format", "delivery_addresses[2].label",
                      "delivery_addresses[3].address"}
    assert await events(session, "company") == []

    r = await api("data_admin").put("/master/company", json=company(delivery_addresses=[]))
    assert r.status_code == 422 and r.json()["details"]["errors"][0]["field"] == "delivery_addresses"
    r = await api("data_admin").put("/master/company", json={**company(), "bank_account": "1234"})
    assert r.status_code == 422                                                      # unknown field refused


# ---------------------------------------------------------------- mailbox
@pytest.mark.asyncio
async def test_mailbox(api, session):
    await fresh(session)
    admin = api("data_admin")
    r = await admin.get("/master/mailbox")
    assert r.json() == {"mailbox": None, "mail_mode": "simulator"}

    r = await admin.put("/master/mailbox", json={"address": " P2P@Company.com "})
    assert r.status_code == 200 and r.json()["mailbox"] == {"address": "p2p@company.com"}
    assert (await admin.put("/master/mailbox", json={"address": "p2p@company.com"})).json()["action"] == "unchanged"
    r = await admin.put("/master/mailbox", json={"address": "not-an-email"})
    assert r.status_code == 422 and r.json()["details"]["errors"][0]["field"] == "address"

    found = await events(session, "mailbox")
    assert len(found) == 1 and found[0]["new"] == {"address": "p2p@company.com"} and found[0]["code"] == "MAILBOX"
