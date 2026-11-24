"""Hierarchy rules (P2P_DESIGN sections 2, 3) against the real database, rolled back after each test."""
import pytest
import pytest_asyncio
from sqlalchemy import select, text

from app.models import OutboxEvent
from app.services.admin_service import AdminError, create_user, grant_role, revoke_role, set_active
from app.services.hierarchy_service import HIERARCHY_LOCK_KEY, hierarchy_view, set_hierarchy

PW = "Sahi-Password-12345"


async def person(session, name, *roles):
    return await create_user(session, email=f"{name}.h@company.com", full_name=name.title(),
                             password=PW, role_keys=list(roles) or ["employee"])


@pytest_asyncio.fixture
async def team(session):
    """partner (top) <- manager <- ravi, plus a finance admin acting."""
    return {
        "admin": await person(session, "hadmin", "finance_admin"),
        "partner": await person(session, "priya", "employee", "partner"),
        "manager": await person(session, "mohan"),
        "ravi": await person(session, "ravi"),
    }


async def last_event(session, user_id):
    return await session.scalar(
        select(OutboxEvent).where(OutboxEvent.event_type == "user.hierarchy_changed",
                                  OutboxEvent.payload["user_id"].astext == str(user_id))
        .order_by(OutboxEvent.id.desc()).limit(1)
    )


@pytest.mark.asyncio
async def test_set_manager_and_partner_writes_event(session, team):
    ravi, manager, partner, admin = team["ravi"], team["manager"], team["partner"], team["admin"]
    await set_hierarchy(session, ravi.id, manager_id=manager.id, partner_id=partner.id, actor_id=admin.id)
    view = await hierarchy_view(session, ravi)
    assert view["reporting_manager"]["full_name"] == "Mohan"
    assert view["reporting_partner"]["email"] == "priya.h@company.com"
    assert view["is_partner"] is False
    assert (await hierarchy_view(session, partner))["is_partner"] is True
    event = await last_event(session, ravi.id)
    assert event.payload["new_manager_id"] == str(manager.id)
    assert event.payload["old_partner_id"] is None and event.payload["actor_id"] == str(admin.id)
    assert "Mohan" not in str(event.payload)  # ids only, no names


@pytest.mark.asyncio
async def test_unset_keeps_and_none_clears(session, team):
    ravi = team["ravi"]
    await set_hierarchy(session, ravi.id, manager_id=team["manager"].id, partner_id=team["partner"].id)
    await set_hierarchy(session, ravi.id, manager_id=None)  # partner not given: kept
    assert ravi.reporting_manager_id is None and ravi.reporting_partner_id == team["partner"].id
    assert (await last_event(session, ravi.id)).payload["actor_id"] == "cli"


@pytest.mark.asyncio
async def test_self_is_refused(session, team):
    ravi = team["ravi"]
    with pytest.raises(AdminError) as as_manager:
        await set_hierarchy(session, ravi.id, manager_id=ravi.id)
    assert as_manager.value.code == "self_reference"
    partner = team["partner"]
    with pytest.raises(AdminError) as as_partner:
        await set_hierarchy(session, partner.id, partner_id=partner.id)
    assert as_partner.value.code == "self_reference"


@pytest.mark.asyncio
async def test_disabled_manager_is_refused(session, team):
    await set_active(session, team["manager"].id, False, team["admin"].id)
    with pytest.raises(AdminError) as caught:
        await set_hierarchy(session, team["ravi"].id, manager_id=team["manager"].id)
    assert caught.value.code == "inactive"


@pytest.mark.asyncio
async def test_partner_needs_partner_role(session, team):
    with pytest.raises(AdminError) as caught:
        await set_hierarchy(session, team["ravi"].id, partner_id=team["manager"].id)
    assert caught.value.code == "not_a_partner"


@pytest.mark.asyncio
async def test_partner_has_no_partner(session, team):
    other = await person(session, "pooja", "partner")
    with pytest.raises(AdminError) as caught:
        await set_hierarchy(session, team["partner"].id, partner_id=other.id)
    assert caught.value.code == "partner_has_partner"


@pytest.mark.asyncio
async def test_manager_loop_is_refused(session, team):
    ravi, manager = team["ravi"], team["manager"]
    await set_hierarchy(session, ravi.id, manager_id=manager.id)
    with pytest.raises(AdminError) as caught:
        await set_hierarchy(session, manager.id, manager_id=ravi.id)  # A -> B -> A
    assert caught.value.code == "manager_loop"


@pytest.mark.asyncio
async def test_hierarchy_write_takes_the_advisory_lock(session, team):
    await set_hierarchy(session, team["ravi"].id, manager_id=team["manager"].id)
    # pg_advisory_xact_lock(bigint) shows up in pg_locks with the key split in two 32-bit halves.
    held = await session.scalar(text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
        "AND ((classid::bigint << 32) | objid::bigint) = :key"
    ), {"key": HIERARCHY_LOCK_KEY})
    assert held == 1


@pytest.mark.asyncio
async def test_grant_partner_to_someone_with_a_partner_is_refused(session, team):
    ravi = team["ravi"]
    await set_hierarchy(session, ravi.id, partner_id=team["partner"].id)
    with pytest.raises(AdminError) as caught:
        await grant_role(session, ravi.id, "partner", team["admin"].id)
    assert caught.value.code == "partner_has_partner"


@pytest.mark.asyncio
async def test_revoke_partner_in_use_is_refused(session, team):
    partner, admin = team["partner"], team["admin"]
    await set_hierarchy(session, team["ravi"].id, partner_id=partner.id)
    with pytest.raises(AdminError) as caught:
        await revoke_role(session, partner.id, "partner", admin.id)
    assert caught.value.status == 409 and caught.value.code == "partner_in_use"
    await set_hierarchy(session, team["ravi"].id, partner_id=None)
    await revoke_role(session, partner.id, "partner", admin.id)  # nobody left: allowed


@pytest.mark.asyncio
async def test_disable_manager_or_partner_in_use_is_refused(session, team):
    ravi, manager, partner, admin = team["ravi"], team["manager"], team["partner"], team["admin"]
    await set_hierarchy(session, ravi.id, manager_id=manager.id, partner_id=partner.id)
    for boss in (manager, partner):
        with pytest.raises(AdminError) as caught:
            await set_active(session, boss.id, False, admin.id)
        assert caught.value.status == 409 and caught.value.code == "in_use"
    await set_active(session, ravi.id, False, admin.id)  # ravi is nobody's boss: allowed
    await set_active(session, manager.id, False, admin.id)  # only a disabled user points at him now
