import pytest
from sqlalchemy import select

from app.cli import CliError, create_admin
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
