from datetime import datetime, timedelta, timezone

import pytest

from app.services.admin_service import (
    AdminError, active_role_rows, create_user, grant_role, revoke_role, set_active,
)
from app.services.auth_service import InvalidCredentials, InvalidToken, login, refresh

PW = "Sahi-Password-12345"


async def people(session):
    admin = await create_user(session, email="adm.test@company.com", full_name="Admin",
                              password=PW, role_keys=["finance_admin"])
    ravi = await create_user(session, email="ravi.test@company.com", full_name="Ravi",
                             password=PW, role_keys=["employee"])
    return admin, ravi


@pytest.mark.asyncio
async def test_disabling_a_user_ends_refresh_and_login(session):
    admin, ravi = await people(session)
    pair = await login(session, ravi.email, PW)
    await set_active(session, ravi.id, False, admin.id)
    with pytest.raises(InvalidToken):
        await refresh(session, pair.refresh_token)
    with pytest.raises(InvalidCredentials):
        await login(session, ravi.email, PW)
    await set_active(session, ravi.id, True, admin.id)
    assert (await login(session, ravi.email, PW)).access_token


@pytest.mark.asyncio
async def test_grant_with_expiry_and_revoke(session):
    admin, ravi = await people(session)
    soon = datetime.now(timezone.utc) + timedelta(days=30)
    await grant_role(session, ravi.id, "auditor", admin.id, soon)
    roles = {r["role"]: r for r in await active_role_rows(session, ravi.id)}
    assert set(roles) == {"employee", "auditor"} and roles["auditor"]["expires_at"]
    with pytest.raises(AdminError) as twice:
        await grant_role(session, ravi.id, "auditor", admin.id)
    assert twice.value.status == 409
    await revoke_role(session, ravi.id, "auditor", admin.id)
    assert [r["role"] for r in await active_role_rows(session, ravi.id)] == ["employee"]
    with pytest.raises(AdminError) as again:
        await revoke_role(session, ravi.id, "auditor", admin.id)
    assert again.value.status == 404


@pytest.mark.asyncio
async def test_admin_cannot_lock_themselves_out(session):
    admin, _ = await people(session)
    with pytest.raises(AdminError, match="own account"):
        await set_active(session, admin.id, False, admin.id)
    with pytest.raises(AdminError, match="own admin role"):
        await revoke_role(session, admin.id, "finance_admin", admin.id)


@pytest.mark.asyncio
async def test_unknown_role_is_refused(session):
    admin, ravi = await people(session)
    with pytest.raises(AdminError) as caught:
        await grant_role(session, ravi.id, "super_boss", admin.id)
    assert caught.value.status == 422
