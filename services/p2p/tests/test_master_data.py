"""Master data service (app/masterdata/service.py) against the real ff_p2p_db, rolled back after each test."""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select, text

from app.clients.identity import IdentityUnavailable
from app.masterdata import service as S
from app.models import Budget, OutboxEvent, Project, Vendor
from tests.conftest import FakeIdentity

ACTOR = uuid.uuid4()


def code(prefix: str) -> str:
    """Unique per test run, so a test never meets rows from another test or real data."""
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"


async def events_for(session, code_: str) -> list[OutboxEvent]:
    rows = await session.scalars(select(OutboxEvent).where(OutboxEvent.payload["code"].astext == code_)
                                 .order_by(OutboxEvent.id))
    return list(rows.all())


async def new_project(session, identity, budget="100000", **extra):
    partner = identity.add(f"p{uuid.uuid4().hex[:4]}@company.com")
    raw = {"project_code": code("PRJ"), "name": "Office fit-out", "partner_user_id": str(partner),
           "budget": budget, **extra}
    project, action = await S.create_project(session, identity, ACTOR, raw)
    return project, partner, action


# ---------------------------------------------------------------- projects and the partner check
@pytest.mark.asyncio
async def test_create_project_with_budget_writes_audit_events(session, identity):
    project, partner, action = await new_project(session, identity, budget="1,20,000.50")
    assert action == "created" and project.partner_user_id == partner and project.status == "active"
    budget = await S.get_budget(session, project.id)
    assert S.budget_view(budget) == {"amount": "120000.50", "spent": "0.00", "committed": "0.00",
                                     "available": "120000.50"}
    events = await events_for(session, project.project_code)
    assert [(e.payload["entity"], e.payload["action"]) for e in events] == [("project", "created"),
                                                                           ("budget", "created")]
    assert events[0].event_type == "p2p.master_data_changed"
    assert events[0].payload["changed_by"] == str(ACTOR) and events[0].payload["old"] is None
    assert events[0].payload["new"]["partner_user_id"] == str(partner)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["not_partner", "inactive", "unknown"])
async def test_owner_must_be_an_active_partner(session, identity, who):
    owner = {"not_partner": lambda: identity.add("e@company.com", partner=False),
             "inactive": lambda: identity.add("x@company.com", active=False),
             "unknown": uuid.uuid4}[who]()
    raw = {"project_code": code("PRJ"), "name": "X", "partner_user_id": str(owner)}
    with pytest.raises(S.MasterDataError) as error:
        await S.create_project(session, identity, ACTOR, raw)
    assert (error.value.status, error.value.code) == (422, "owner_not_partner")
    assert await S.find_project(session, raw["project_code"]) is None


@pytest.mark.asyncio
async def test_identity_down_saves_nothing(session):
    up = FakeIdentity()
    partner = up.add("p@company.com")
    down = FakeIdentity(up.people, down=True)
    raw = {"project_code": code("PRJ"), "name": "X", "partner_user_id": str(partner)}
    with pytest.raises(IdentityUnavailable):
        await S.create_project(session, down, ACTOR, raw)
    assert await S.find_project(session, raw["project_code"]) is None
    assert await events_for(session, raw["project_code"]) == []


@pytest.mark.asyncio
async def test_changing_the_owner_checks_the_new_owner(session, identity):
    project, _, _ = await new_project(session, identity)
    employee = identity.add("emp@company.com", partner=False)
    with pytest.raises(S.MasterDataError) as error:
        await S.update_project(session, identity, ACTOR, project.project_code,
                               {"partner_user_id": str(employee)})
    assert error.value.code == "owner_not_partner"
    other = identity.add("other@company.com")
    _, action = await S.update_project(session, identity, ACTOR, project.project_code,
                                       {"partner_user_id": str(other), "status": "closed"})
    assert action == "updated" and project.partner_user_id == other and project.status == "closed"
    last = (await events_for(session, project.project_code))[-1].payload
    assert set(last["new"]) == {"partner_user_id", "status"}   # only the changed fields
    assert last["old"]["status"] == "active"


@pytest.mark.asyncio
async def test_same_create_twice_returns_it_other_values_conflict(session, identity):
    project, partner, _ = await new_project(session, identity)
    raw = {"project_code": project.project_code, "name": "Office fit-out", "partner_user_id": str(partner),
           "budget": "100000"}
    again, action = await S.create_project(session, identity, ACTOR, raw)
    assert (again.id, action) == (project.id, "unchanged")
    with pytest.raises(S.MasterDataError) as error:
        await S.create_project(session, identity, ACTOR, {**raw, "name": "Other name"})
    assert (error.value.status, error.value.code) == (409, "already_exists")


@pytest.mark.asyncio
async def test_update_that_changes_nothing_writes_no_event(session, identity):
    project, _, _ = await new_project(session, identity)
    before = len(await events_for(session, project.project_code))
    _, action = await S.update_project(session, identity, ACTOR, project.project_code, {"name": "Office fit-out"})
    assert action == "unchanged"
    assert len(await events_for(session, project.project_code)) == before


@pytest.mark.asyncio
async def test_field_errors_are_all_reported(session, identity):
    with pytest.raises(S.MasterDataError) as error:
        await S.create_project(session, identity, ACTOR, {"project_code": "bad code!", "name": " ",
                                                          "partner_user_id": "nope", "status": "open"})
    fields = {e["field"] for e in error.value.details["errors"]}
    assert fields == {"project_code", "name", "partner_user_id", "status"}


# ---------------------------------------------------------------- budget
async def use_budget(session, project, spent, committed):
    """Later batches (PO, payment) set spent and committed; here we set them directly."""
    await session.execute(text("UPDATE budgets SET spent = :s, committed = :c WHERE project_id = :p"),
                          {"s": spent, "c": committed, "p": project.id})


@pytest.mark.asyncio
async def test_budget_cannot_go_below_spent_plus_committed(session, identity):
    project, _, _ = await new_project(session, identity, budget="100000")
    await use_budget(session, project, 30000, 20000)
    with pytest.raises(S.MasterDataError) as error:
        await S.update_budget(session, ACTOR, project.project_code, {"amount": "49999.99"})
    assert (error.value.status, error.value.code) == (422, "budget_below_used")
    assert error.value.details == {"spent": "30000.00", "committed": "20000.00", "minimum": "50000.00"}
    budget = await S.get_budget(session, project.id)
    assert budget.amount == Decimal("100000.00")                 # nothing saved

    _, budget, action = await S.update_budget(session, ACTOR, project.project_code, {"amount": "50000"})
    assert action == "updated"                                    # exactly equal is allowed
    assert S.budget_view(budget)["available"] == "0.00"
    last = (await events_for(session, project.project_code))[-1].payload
    assert (last["entity"], last["old"], last["new"]) == ("budget", {"amount": "100000.00"}, {"amount": "50000.00"})


@pytest.mark.asyncio
async def test_budget_update_locks_the_row(session, identity):
    """The budget row is read with SELECT ... FOR UPDATE before the check.
    (Rows in a test transaction are invisible to a second connection, and tests never commit,
    so we check the statement PostgreSQL received and the lock mark on the row itself.)"""
    project, _, _ = await new_project(session, identity)
    statements = []
    sync_engine = (await session.connection()).sync_engine

    def watch(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", watch)
    try:
        await S.update_budget(session, ACTOR, project.project_code, {"amount": "200000"})
    finally:
        event.remove(sync_engine, "before_cursor_execute", watch)
    locking = [s for s in statements if "FROM budgets" in s and "FOR UPDATE" in s]
    assert len(locking) == 1
    # A locked row carries the locking transaction in xmax (0 = never locked or updated).
    xmax = await session.scalar(text("SELECT xmax::text FROM budgets WHERE project_id = :p"), {"p": project.id})
    assert xmax != "0"


# ---------------------------------------------------------------- tasks
@pytest.mark.asyncio
async def test_task_code_is_unique_only_inside_its_project(session, identity):
    first, _, _ = await new_project(session, identity)
    second, _, _ = await new_project(session, identity)
    for project in (first, second):
        _, task, action = await S.create_task(session, ACTOR, project.project_code, {"task_code": "t01",
                                                                                      "name": "Design"})
        assert (task.task_code, action) == ("T01", "created")
    with pytest.raises(S.MasterDataError) as error:
        await S.create_task(session, ACTOR, first.project_code, {"task_code": "T01", "name": "Other"})
    assert error.value.code == "already_exists"
    _, task, action = await S.update_task(session, ACTOR, first.project_code, "T01", {"status": "closed"})
    assert (task.status, action) == ("closed", "updated")


# ---------------------------------------------------------------- items
@pytest.mark.asyncio
async def test_item_create_update_and_type_check(session):
    item_code = code("ITM")
    item, action = await S.create_item(session, ACTOR, {"item_code": item_code, "name": "iPhone 16",
                                                        "item_type": "goods", "category": "Phones"})
    assert action == "created" and item.unit == "each" and item.status == "active"
    _, action = await S.update_item(session, ACTOR, item_code, {"status": "inactive"})
    assert action == "updated" and item.status == "inactive"
    with pytest.raises(S.MasterDataError) as error:
        await S.create_item(session, ACTOR, {"item_code": code("ITM"), "name": "X", "item_type": "software"})
    assert error.value.details["errors"][0]["field"] == "item_type"


# ---------------------------------------------------------------- vendors
async def vendor(session, **raw):
    return await S.create_vendor(session, ACTOR, {"name": f"Vendor {uuid.uuid4().hex[:6]}", **raw})


@pytest.mark.asyncio
async def test_blank_vendor_code_gets_the_next_number(session):
    first, _ = await vendor(session)
    second, _ = await vendor(session)
    n = int(first.vendor_code[1:])
    assert first.vendor_code == f"V{n:04d}" and second.vendor_code == f"V{n + 1:04d}"


@pytest.mark.asyncio
async def test_a_code_typed_by_hand_is_skipped(session):
    first, _ = await vendor(session)
    n = int(first.vendor_code[1:])
    typed = f"V{n + 1:04d}"
    if await S.find_vendor(session, typed) is None:
        await vendor(session, vendor_code=typed)
    nxt, _ = await vendor(session)
    assert int(nxt.vendor_code[1:]) > n + 1                      # V{n+1} was taken, so it was skipped


def test_vendor_code_never_cuts_digits():
    assert f"V{10000:04d}" == "V10000"


def new_gstin() -> str:
    """A valid, random GSTIN: 2 digits, 5 letters, 4 digits, letter, 1-9/A-Z, 'Z', 1 character."""
    letters = uuid.uuid4().hex[:5].upper().translate(str.maketrans("0123456789", "GHIJKLMNOP"))
    return f"27{letters}1234F1Z5"


@pytest.mark.asyncio
async def test_gstin_unique_pan_not(session):
    gstin = new_gstin()
    first, _ = await vendor(session, gstin=gstin, pan="ABCDE1234F")
    with pytest.raises(S.MasterDataError) as error:
        await vendor(session, gstin=gstin.lower())
    assert (error.value.status, error.value.code) == (409, "gstin_taken")
    second, action = await vendor(session, pan="ABCDE1234F")       # same PAN is fine
    assert action == "created" and second.pan == first.pan
    with pytest.raises(S.MasterDataError) as error:                 # also on edit
        await S.update_vendor(session, ACTOR, second.vendor_code, {"gstin": gstin})
    assert error.value.code == "gstin_taken"


@pytest.mark.asyncio
async def test_vendor_audit_masks_pan_gstin_and_phone(session):
    v, _ = await vendor(session, pan="ABCDE1234F", gstin=new_gstin(), phone="9876543210",
                        quote_email="Sales@Acme.example")
    payload = (await events_for(session, v.vendor_code))[0].payload["new"]
    assert payload["pan"] == "******234F" and payload["gstin"] == "***********F1Z5"
    assert payload["phone"] == "******3210"
    assert v.pan == "ABCDE1234F" and v.quote_email == "sales@acme.example"   # stored in full
    _, action = await S.update_vendor(session, ACTOR, v.vendor_code, {"pan": "ZZZZZ1234F"})
    assert action == "updated"            # a change hidden by the mask is still seen as a change


# ---------------------------------------------------------------- possible duplicate (form only, P1.3b)
async def counts(session) -> tuple[int, int]:
    return (await session.scalar(select(func.count()).select_from(Vendor)),
            await session.scalar(select(func.count()).select_from(OutboxEvent)))


@pytest.mark.asyncio
async def test_same_name_without_code_or_gstin_is_a_possible_duplicate(session):
    word = uuid.uuid4().hex[:6]
    first, _ = await S.create_vendor(session, ACTOR, {"name": f"Acme {word} Traders"})
    before = await counts(session)
    with pytest.raises(S.MasterDataError) as error:
        await S.create_vendor(session, ACTOR, {"name": f"  acme   {word.upper()}  TRADERS "})
    assert (error.value.status, error.value.code) == (409, "possible_duplicate")
    assert error.value.details == {"vendor_code": first.vendor_code, "name": first.name, "status": "active"}
    assert first.vendor_code in error.value.message
    assert await counts(session) == before                            # nothing saved, no event


@pytest.mark.asyncio
async def test_create_anyway_makes_a_new_vendor_and_the_event_names_the_existing_code(session):
    name = f"Dup Vendor {uuid.uuid4().hex[:6]}"
    first, _ = await S.create_vendor(session, ACTOR, {"name": name})
    second, action = await S.create_vendor(session, ACTOR, {"name": name.lower()}, confirm_new=True)
    assert action == "created" and second.vendor_code != first.vendor_code
    assert int(second.vendor_code[1:]) > int(first.vendor_code[1:])
    assert (await events_for(session, second.vendor_code))[0].payload["confirmed_duplicate_of"] == first.vendor_code
    assert "confirmed_duplicate_of" not in (await events_for(session, first.vendor_code))[0].payload


@pytest.mark.asyncio
async def test_confirm_new_without_a_match_adds_nothing_to_the_event(session):
    v, _ = await S.create_vendor(session, ACTOR, {"name": f"Fresh {uuid.uuid4().hex[:6]}"}, confirm_new=True)
    assert "confirmed_duplicate_of" not in (await events_for(session, v.vendor_code))[0].payload


@pytest.mark.asyncio
async def test_no_name_check_with_a_gstin_or_a_typed_code(session):
    name = f"Named Vendor {uuid.uuid4().hex[:6]}"
    await S.create_vendor(session, ACTOR, {"name": name})
    _, action = await S.create_vendor(session, ACTOR, {"name": name, "gstin": new_gstin()})
    assert action == "created"
    _, action = await S.create_vendor(session, ACTOR, {"name": name, "vendor_code": code("VX")})
    assert action == "created"


@pytest.mark.asyncio
async def test_an_inactive_vendor_with_the_same_name_also_counts(session):
    name = f"Old Vendor {uuid.uuid4().hex[:6]}"
    old, _ = await S.create_vendor(session, ACTOR, {"name": name, "status": "inactive"})
    with pytest.raises(S.MasterDataError) as error:
        await S.create_vendor(session, ACTOR, {"name": name})
    assert error.value.details["vendor_code"] == old.vendor_code and error.value.details["status"] == "inactive"


# ---------------------------------------------------------------- vendor-item mapping
@pytest.mark.asyncio
async def test_mapping_price_change_sets_price_updated_at(session):
    item, _ = await S.create_item(session, ACTOR, {"item_code": code("ITM"), "name": "Laptop", "item_type": "goods"})
    v, _ = await vendor(session)
    mapping, _, _, action = await S.create_vendor_item(session, ACTOR, {
        "vendor_code": v.vendor_code.lower(), "item_code": item.item_code, "latest_price": "80000",
        "lead_time_days": "7"})
    assert action == "created" and mapping.latest_price == Decimal("80000.00") and mapping.lead_time_days == 7
    first_time = mapping.price_updated_at
    await session.execute(text("SELECT pg_sleep(0.01)"))
    mapping, _, _, action = await S.update_vendor_item(session, ACTOR, v.vendor_code, item.item_code,
                                                       {"latest_price": "82000"})
    assert action == "updated" and mapping.price_updated_at > first_time
    with pytest.raises(S.MasterDataError) as error:
        await S.create_vendor_item(session, ACTOR, {"vendor_code": "NOPE-1", "item_code": item.item_code,
                                                    "latest_price": "1"})
    assert error.value.code == "vendor_not_found"


# ---------------------------------------------------------------- my projects
@pytest.mark.asyncio
async def test_my_projects_shows_only_own_projects_with_tasks(session, identity):
    mine, partner, _ = await new_project(session, identity)
    await new_project(session, identity)                            # someone else's
    await S.create_task(session, ACTOR, mine.project_code, {"task_code": "T02", "name": "Build"})
    await S.create_task(session, ACTOR, mine.project_code, {"task_code": "T01", "name": "Design"})
    projects = await S.my_projects(session, partner)
    assert projects == [{"project_code": mine.project_code, "name": "Office fit-out",
                         "partner_user_id": str(partner), "status": "active",
                         "tasks": [{"task_code": "T01", "name": "Design", "status": "active"},
                                   {"task_code": "T02", "name": "Build", "status": "active"}]}]
    assert await S.my_projects(session, uuid.uuid4()) == []


def test_nothing_has_bank_columns():
    for model in (Vendor, Project, Budget):
        assert not [c for c in model.__table__.columns if "bank" in c.name or "ifsc" in c.name]
