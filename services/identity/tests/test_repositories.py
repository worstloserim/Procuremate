from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Role, User, UserRole
from app.repositories import roles as roles_repo
from app.repositories import users as users_repo


async def new_user(session, email: str) -> User:
    user = User(full_name="Repo Test", email=email)
    session.add(user)
    await session.flush()
    return user


async def role_ids(session) -> dict[str, object]:
    return dict((await session.execute(select(Role.role_key, Role.id))).all())


@pytest.mark.asyncio
async def test_get_by_email_ignores_case_and_spaces(session):
    user = await new_user(session, "repo.case@company.com")
    found = await users_repo.get_by_email(session, "  REPO.Case@Company.COM ")
    assert found is not None and found.id == user.id


@pytest.mark.asyncio
async def test_get_by_email_unknown_gives_none(session):
    assert await users_repo.get_by_email(session, "koi.nahi@company.com") is None


@pytest.mark.asyncio
async def test_only_active_roles_are_returned(session):
    user = await new_user(session, "repo.roles@company.com")
    ids = await role_ids(session)
    now = datetime.now(timezone.utc)
    session.add_all([
        # chalu, hamesha ke liye
        UserRole(user_id=user.id, role_id=ids["employee"]),
        # revoke ho chuka
        UserRole(user_id=user.id, role_id=ids["auditor"], revoked_at=now),
        # expire ho chuka (10 din pehle diya, kal khatam)
        UserRole(user_id=user.id, role_id=ids["knowledge_admin"],
                 assigned_at=now - timedelta(days=10), expires_at=now - timedelta(days=1)),
        # chalu, par 5 din mein khatam hoga
        UserRole(user_id=user.id, role_id=ids["finance_support_agent"],
                 expires_at=now + timedelta(days=5)),
    ])
    await session.flush()

    active = await roles_repo.active_roles(session, user.id)
    assert [r.role_key for r in active] == ["employee", "finance_support_agent"]
    assert all(r.scope_type == "global" for r in active)


@pytest.mark.asyncio
async def test_role_disappears_after_its_expiry(session):
    user = await new_user(session, "repo.expiry@company.com")
    ids = await role_ids(session)
    session.add(UserRole(user_id=user.id, role_id=ids["finance_support_agent"],
                         expires_at=datetime.now(timezone.utc) + timedelta(days=5)))
    await session.flush()

    six_days_later = datetime.now(timezone.utc) + timedelta(days=6)
    assert await roles_repo.active_roles(session, user.id, now=six_days_later) == []