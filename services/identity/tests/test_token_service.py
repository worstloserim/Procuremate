import uuid
from datetime import timedelta

import uuid
from datetime import timedelta

import jwt
import pytest
from sqlalchemy import func, select

from app.core.tokens import signing_key
from app.models import RefreshToken, Role, User, UserRole
from app.repositories import roles as roles_repo
from app.services.token_service import hash_refresh_token, issue_pair
from app.settings import get_settings

SETTINGS = get_settings()


def read_access(token: str) -> dict:
    return jwt.decode(
        token, signing_key().private_key.public_key(), algorithms=["RS256"],
        audience=SETTINGS.jwt_audience, issuer=SETTINGS.jwt_issuer,
    )


async def user_with_roles(session, email: str, active: list[str], revoked: list[str]) -> User:
    user = User(full_name="Pair Test", email=email, department="Accounts Payable")
    session.add(user)
    await session.flush()
    ids = dict((await session.execute(select(Role.role_key, Role.id))).all())
    for key in active:
        session.add(UserRole(user_id=user.id, role_id=ids[key]))
    for key in revoked:
        # func.now() = Postgres ka now(), jo assigned_at ke barabar hai (chk_role_revocation pass)
        session.add(UserRole(user_id=user.id, role_id=ids[key], revoked_at=func.now()))
    await session.flush()
    return user


@pytest.mark.asyncio
async def test_pair_has_access_token_and_only_a_hash_is_stored(session):
    user = await user_with_roles(session, "pair.one@company.com", ["employee"], [])
    roles = await roles_repo.active_roles(session, user.id)
    pair = await issue_pair(session, user, roles, family_id=uuid.uuid4())

    assert pair.expires_in == 15 * 60
    claims = read_access(pair.access_token)
    assert claims["sub"] == str(user.id)
    assert claims["department"] == "Accounts Payable"

    row = await session.scalar(select(RefreshToken).where(RefreshToken.user_id == user.id))
    assert row.token_hash == hash_refresh_token(pair.refresh_token)
    assert row.token_hash != pair.refresh_token  # asli token DB mein nahi
    assert row.expires_at - row.created_at > timedelta(days=6, hours=23)  # ~7 din


@pytest.mark.asyncio
async def test_revoked_role_never_reaches_the_token(session):
    # Design test 3: revoked role naye token mein nahi aana chahiye
    user = await user_with_roles(session, "pair.two@company.com", ["employee"], ["auditor"])
    roles = await roles_repo.active_roles(session, user.id)
    pair = await issue_pair(session, user, roles, family_id=uuid.uuid4())

    assert read_access(pair.access_token)["roles"] == [{"role": "employee", "scope": "global"}]


@pytest.mark.asyncio
async def test_two_pairs_in_one_family_get_different_refresh_tokens(session):
    user = await user_with_roles(session, "pair.three@company.com", ["employee"], [])
    roles = await roles_repo.active_roles(session, user.id)
    family = uuid.uuid4()
    first = await issue_pair(session, user, roles, family_id=family)
    second = await issue_pair(session, user, roles, family_id=family)

    assert first.refresh_token != second.refresh_token
    rows = (await session.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id))).all()
    assert len(rows) == 2 and {r.family_id for r in rows} == {family}