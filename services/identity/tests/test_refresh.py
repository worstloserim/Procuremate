from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.security import passwords
from app.models import OutboxEvent, RefreshToken, Role, User, UserRole
from app.services.auth_service import InvalidToken, login, logout, refresh

PASSWORD = "Sahi-Password-12345"


async def logged_in(session, email: str):
    user = User(full_name="Refresh Test", email=email, password_hash=passwords.hash(PASSWORD))
    session.add(user)
    await session.flush()
    employee = await session.scalar(select(Role.id).where(Role.role_key == "employee"))
    session.add(UserRole(user_id=user.id, role_id=employee))
    await session.flush()
    return user, await login(session, email, PASSWORD)


@pytest.mark.asyncio
async def test_refresh_gives_new_pair_and_marks_old_used(session):
    # Design test 4
    user, first = await logged_in(session, "refresh.ok@company.com")
    second = await refresh(session, first.refresh_token)
    assert second.refresh_token != first.refresh_token
    third = await refresh(session, second.refresh_token)  # naya wala bhi chalta hai
    assert third.access_token
    rows = (await session.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id))).all()
    assert sum(r.used_at is not None for r in rows) == 2


@pytest.mark.asyncio
async def test_reusing_an_old_token_revokes_the_whole_family(session):
    # Design test 5
    user, first = await logged_in(session, "refresh.reuse@company.com")
    second = await refresh(session, first.refresh_token)
    with pytest.raises(InvalidToken):
        await refresh(session, first.refresh_token)  # chor ne purana token use kiya
    with pytest.raises(InvalidToken):
        await refresh(session, second.refresh_token)  # asli user ka bhi band
    events = (await session.scalars(
        select(OutboxEvent.event_type).where(OutboxEvent.payload["user_id"].astext == str(user.id))
    )).all()
    assert "token.reuse_detected" in events


@pytest.mark.asyncio
async def test_disabled_user_cannot_refresh(session):
    # Design test 6
    user, pair = await logged_in(session, "refresh.off@company.com")
    user.is_active = False
    await session.flush()
    with pytest.raises(InvalidToken):
        await refresh(session, pair.refresh_token)


@pytest.mark.asyncio
async def test_expired_refresh_token_is_rejected(session):
    _, pair = await logged_in(session, "refresh.old@company.com")
    eight_days_later = datetime.now(timezone.utc) + timedelta(days=8)
    with pytest.raises(InvalidToken):
        await refresh(session, pair.refresh_token, now=eight_days_later)


@pytest.mark.asyncio
async def test_logout_ends_the_session(session):
    _, pair = await logged_in(session, "refresh.logout@company.com")
    await logout(session, pair.refresh_token)
    with pytest.raises(InvalidToken):
        await refresh(session, pair.refresh_token)
    await logout(session, "ek-galat-token-jo-hai-hi-nahi-123")  # galat token: chupchaap