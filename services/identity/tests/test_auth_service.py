from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import select

from app.core.security import passwords
from app.core.tokens import signing_key
from app.models import OutboxEvent, Role, User, UserRole
from app.services.auth_service import InvalidCredentials, login
from app.settings import get_settings

PASSWORD = "Sahi-Password-12345"
SETTINGS = get_settings()


async def make_user(session, email: str, *, active: bool = True) -> User:
    user = User(full_name="Login Test", email=email, is_active=active,
                password_hash=passwords.hash(PASSWORD))
    session.add(user)
    await session.flush()
    employee_id = await session.scalar(select(Role.id).where(Role.role_key == "employee"))
    session.add(UserRole(user_id=user.id, role_id=employee_id))
    await session.flush()
    return user


async def events_of(session, user: User) -> list[str]:
    rows = await session.scalars(
        select(OutboxEvent.event_type)
        .where(OutboxEvent.payload["user_id"].astext == str(user.id))
        .order_by(OutboxEvent.id)
    )
    return list(rows)


@pytest.mark.asyncio
async def test_correct_login_gives_tokens_with_roles(session):
    # Design test 1
    user = await make_user(session, "login.ok@company.com")
    pair = await login(session, "LOGIN.OK@company.com", PASSWORD)

    claims = jwt.decode(pair.access_token, signing_key().private_key.public_key(),
                        algorithms=["RS256"], audience=SETTINGS.jwt_audience,
                        issuer=SETTINGS.jwt_issuer)
    assert claims["roles"] == [{"role": "employee", "scope": "global"}]
    await session.refresh(user)
    assert user.last_login_at is not None
    assert await events_of(session, user) == ["user.login_succeeded"]


@pytest.mark.asyncio
async def test_wrong_password_counts_up(session):
    user = await make_user(session, "login.count@company.com")
    for _ in range(2):
        with pytest.raises(InvalidCredentials):
            await login(session, user.email, "galat-password-123")
    assert user.failed_login_count == 2
    assert user.locked_until is None


@pytest.mark.asyncio
async def test_fifth_failure_locks_even_the_right_password(session):
    # Design test 2
    user = await make_user(session, "login.lock@company.com")
    for _ in range(5):
        with pytest.raises(InvalidCredentials):
            await login(session, user.email, "galat-password-123")

    assert user.locked_until is not None
    assert user.failed_login_count == 0  # agle mauke ke liye wapas 0
    with pytest.raises(InvalidCredentials):
        await login(session, user.email, PASSWORD)  # sahi password bhi nahi chalega
    assert "user.locked" in await events_of(session, user)


@pytest.mark.asyncio
async def test_lock_ends_after_lock_minutes(session):
    user = await make_user(session, "login.unlock@company.com")
    for _ in range(5):
        with pytest.raises(InvalidCredentials):
            await login(session, user.email, "galat-password-123")

    sixteen_minutes_later = datetime.now(timezone.utc) + timedelta(minutes=16)
    pair = await login(session, user.email, PASSWORD, now=sixteen_minutes_later)
    assert pair.access_token


@pytest.mark.asyncio
async def test_unknown_email_and_inactive_user_get_the_same_error(session):
    inactive = await make_user(session, "login.off@company.com", active=False)
    with pytest.raises(InvalidCredentials):
        await login(session, "koi.nahi@company.com", PASSWORD)
    with pytest.raises(InvalidCredentials):
        await login(session, inactive.email, PASSWORD)  # sahi password, par account band
    assert await events_of(session, inactive) == ["user.login_failed"]