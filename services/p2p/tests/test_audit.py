"""C2: the auditor's read-only search over P2P's outbox events (owner decision 29 Nov, option A). Every test rolls back;
filters use unique test values, because the dev database may hold committed events."""
import csv
import io
import uuid
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import func, select

from app.api import audit as AUDIT_API
from app.audit import search as AUDIT
from app.models import OutboxEvent
from tests.purchase_data import tag
from tests.test_approval_api import api  # noqa: F401  (the api fixture)
from tests.test_sourcing import raise_sourcing, world  # noqa: F401  (the world fixture)


async def event(session, event_type: str, when: datetime | None = None, request_id: str | None = None, **payload):
    row = OutboxEvent(event_type=event_type, payload=payload, request_id=request_id)
    if when:
        row.occurred_at = when
    session.add(row)
    await session.flush()
    return row


async def get(api, path: str, role: str = "auditor"):  # noqa: F811
    return await api(role).get(path)


@pytest.mark.asyncio
async def test_only_the_auditor_reads_the_trail(api, session):  # noqa: F811
    for role in ("finance_support_agent", "finance_admin", "data_admin", "procurement", "partner", "employee"):
        assert (await get(api, "/audit/events", role)).status_code == 403, role
        assert (await get(api, "/audit/events.csv", role)).status_code == 403, role
    assert (await get(api, "/audit/events?limit=1")).status_code == 200


@pytest.mark.asyncio
async def test_ticket_and_project_find_the_ticket_family_events(api, session, identity, world):  # noqa: F811
    ticket, _ = await raise_sourcing(session, identity, world)
    number = ticket.ticket_number
    found = (await get(api, f"/audit/events?ticket={number.lower()}&limit=200")).json()["events"]
    assert found and {e["ticket_number"] for e in found} == {number}
    by_project = (await get(api, f"/audit/events?project={world.project.project_code}&limit=200")).json()["events"]
    assert number in {e["ticket_number"] for e in by_project}
    both = (await get(api, f"/audit/events?ticket={number}&project=NOPE{tag()}")).json()["events"]
    assert both == []                                                       # filters are combined with AND


@pytest.mark.asyncio
async def test_po_vendor_person_type_and_dates(api, session):  # noqa: F811
    t = tag()
    person = uuid.uuid4()
    await event(session, f"p2p.test_po_{t}", po_number=f"PO/{t}/00001")
    await event(session, f"p2p.test_vendor_{t}", vendor_code=f"V{t}")
    await event(session, f"p2p.test_person_{t}", by=str(person))
    await event(session, f"p2p.test_old_{t}", when=datetime(2001, 3, 5, 12, tzinfo=timezone.utc))
    await event(session, f"p2p.test_old_{t}", when=datetime(2001, 3, 9, 12, tzinfo=timezone.utc))

    def types(r):
        return [e["event_type"] for e in r.json()["events"]]

    assert types(await get(api, f"/audit/events?po=PO/{t}/00001")) == [f"p2p.test_po_{t}"]
    assert types(await get(api, f"/audit/events?vendor=v{t}")) == [f"p2p.test_vendor_{t}"]
    assert types(await get(api, f"/audit/events?person={person}")) == [f"p2p.test_person_{t}"]
    r = await get(api, f"/audit/events?event_type=p2p.test_old_{t}&date_from=2001-03-01&date_to=2001-03-05")
    assert len(r.json()["events"]) == 1                                    # the 9 March one is outside
    assert (await get(api, "/audit/events?person=not-a-uuid")).status_code == 422


@pytest.mark.asyncio
async def test_old_unmasked_payloads_are_masked_on_the_way_out(api, session):  # noqa: F811
    t = tag()
    await event(session, f"p2p.test_mask_{t}", reason="mail a.b@vendor.example or call 9876543210",
                vendor_email="sales@vendor.example", gstin="27ABCDE1234F1Z5", delivery_address="5 MG Road, Pune",
                note="account 123456789012", nested={"phone": "+91 98765 43210"})
    e = (await get(api, f"/audit/events?event_type=p2p.test_mask_{t}")).json()["events"][0]["payload"]
    text = str(e)
    for secret in ("a.b@vendor.example", "9876543210", "sales@vendor.example", "27ABCDE1234F1Z5", "MG Road",
                   "123456789012", "98765 43210"):
        assert secret not in text, secret
    assert e["gstin"].endswith("1Z5") and e["vendor_email"] == "[hidden]" and e["nested"]["phone"] == "[hidden]"


def test_dates_are_not_mistaken_for_phone_numbers():
    """C4 fix: ISO dates and timestamps in payloads stay readable; a phone number is still masked."""
    payload = {"deliver_by": "2026-12-20", "at": "2026-11-29T10:15:00+00:00", "note": "call 9876543210"}
    out = AUDIT.masked(payload)
    assert out["deliver_by"] == "2026-12-20" and out["at"] == "2026-11-29T10:15:00+00:00"
    assert "9876543210" not in out["note"]


@pytest.mark.asyncio
async def test_paging_with_before_id(api, session):  # noqa: F811
    t = tag()
    for _ in range(3):
        await event(session, f"p2p.test_page_{t}")
    first = (await get(api, f"/audit/events?event_type=p2p.test_page_{t}&limit=2")).json()
    assert len(first["events"]) == 2 and first["next_before_id"] == first["events"][-1]["id"]
    rest = (await get(api, f"/audit/events?event_type=p2p.test_page_{t}&limit=2"
                           f"&before_id={first['next_before_id']}")).json()
    assert len(rest["events"]) == 1 and rest["next_before_id"] is None


@pytest.mark.asyncio
async def test_names_come_from_identity_fail_soft(api, session, identity):  # noqa: F811
    t = tag()
    agent = identity.add_agent(f"audit.agent{t}@company.com")
    await event(session, f"p2p.test_names_{t}", by=str(agent))
    body = (await get(api, f"/audit/events?event_type=p2p.test_names_{t}")).json()
    assert body["names"] == {str(agent): identity.people[agent]["full_name"]}
    identity.down = True                                                    # Identity down: no names, still 200
    r = await get(api, f"/audit/events?event_type=p2p.test_names_{t}")
    assert r.status_code == 200 and r.json()["names"] == {} and len(r.json()["events"]) == 1


def test_formula_cells_get_an_apostrophe():
    for bad in ("=SUM(A1)", "+1", "-2", "@cmd", "\tx", "\rx"):
        assert AUDIT.safe_cell(bad) == "'" + bad
    assert AUDIT.safe_cell("RT0000001") == "RT0000001" and AUDIT.safe_cell(None) == ""


@pytest.mark.asyncio
async def test_csv_export_is_formula_safe_limited_and_not_cached(api, session, monkeypatch):  # noqa: F811
    t = tag()
    for i in range(3):
        await event(session, f"p2p.test_csv_{t}", request_id=f"=HYPERLINK(\"x\")-{i}", ticket_number=f"-RT{t}")
    monkeypatch.setattr(AUDIT, "CSV_LIMIT", 2)
    r = await get(api, f"/audit/events.csv?event_type=p2p.test_csv_{t}")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == list(AUDIT.CSV_COLUMNS) and len(rows) == 3          # header + the 2-row limit
    for row in rows[1:]:
        assert row[3] == f"'-RT{t}" and row[4].startswith("'=HYPERLINK")
        assert all(not cell.startswith(AUDIT._FORMULA_START) for cell in row)


@pytest.mark.asyncio
async def test_the_search_writes_nothing_and_logs_only_filter_names(api, session, monkeypatch):  # noqa: F811
    t = tag()
    await event(session, f"p2p.test_log_{t}", vendor_code=f"V{t}")
    before = await session.scalar(select(func.count()).select_from(OutboxEvent))
    logged = []
    monkeypatch.setattr(AUDIT_API.log, "info", lambda msg, extra=None: logged.append((msg, extra)))
    await get(api, f"/audit/events?vendor=V{t}&date_from={date(2001, 1, 1)}")
    await get(api, f"/audit/events.csv?vendor=V{t}")
    assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == before   # no outbox event
    assert logged[0] == ("audit_search", {"filters": ["vendor", "date_from"], "rows": 1, "export": False})
    assert logged[1] == ("audit_search", {"filters": ["vendor"], "rows": 1, "export": True})
    assert f"V{t}" not in str(logged)                                      # never the values
