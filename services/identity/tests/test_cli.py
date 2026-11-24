import pytest
from sqlalchemy import select

from app.cli import CliError, build_parser, create_admin, hierarchy_text, set_hierarchy_by_email
from app.services.admin_service import create_user
from app.core.security import passwords
from app.models import OutboxEvent, Role, UserRole

GOOD_PASSWORD = "Bahut-Lamba-Password-123"


@pytest.mark.asyncio
async def test_creates_user_with_admin_role_and_event(session):
    user = await create_admin(
        session, email="  Test.Admin@Company.com ", full_name="Test Admin", password=GOOD_PASSWORD
    )
    assert user.email == "test.admin@company.com"
    assert passwords.verify(user.password_hash, GOOD_PASSWORD)
    role_keys = (await session.scalars(
        select(Role.role_key).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user.id)
    )).all()
    assert role_keys == ["finance_admin"]
    event = await session.scalar(
        select(OutboxEvent).where(OutboxEvent.payload["user_id"].astext == str(user.id))
    )
    assert event.event_type == "role.granted"
    assert GOOD_PASSWORD not in str(event.payload)


@pytest.mark.asyncio
async def test_short_password_is_refused(session):
    with pytest.raises(CliError, match="12"):
        await create_admin(session, email="short@company.com", full_name="S", password="short")


@pytest.mark.asyncio
async def test_same_email_twice_is_refused(session):
    await create_admin(session, email="twice@company.com", full_name="T", password=GOOD_PASSWORD)
    with pytest.raises(CliError, match="already exists"):
        await create_admin(session, email="TWICE@Company.com", full_name="T2", password=GOOD_PASSWORD)


async def cli_team(session):
    for name, roles in [("kpartner", ["partner"]), ("kmanager", ["employee"]), ("kravi", ["employee"])]:
        await create_user(session, email=f"{name}@company.com", full_name=name.title(),
                          password=GOOD_PASSWORD, role_keys=roles)


@pytest.mark.asyncio
async def test_set_and_show_hierarchy_by_email(session):
    await cli_team(session)
    user = await set_hierarchy_by_email(session, " KRavi@Company.com ", manager_email="kmanager@company.com",
                                        partner_email="kpartner@company.com")
    assert user.reporting_manager_id and user.reporting_partner_id
    shown = await hierarchy_text(session, "kravi@company.com")
    assert "reporting manager: Kmanager <kmanager@company.com>" in shown
    assert "reporting partner: Kpartner <kpartner@company.com>" in shown
    await set_hierarchy_by_email(session, "kravi@company.com", no_manager=True)
    assert "reporting manager: -" in await hierarchy_text(session, "kravi@company.com")


@pytest.mark.asyncio
async def test_unknown_email_is_an_error(session):
    await cli_team(session)
    with pytest.raises(CliError, match="No user with email"):
        await set_hierarchy_by_email(session, "kravi@company.com", manager_email="nobody@company.com")


def test_manager_email_and_no_manager_cannot_be_used_together():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["set-hierarchy", "--email", "a@b.com", "--manager-email", "m@b.com",
                                   "--no-manager"])
