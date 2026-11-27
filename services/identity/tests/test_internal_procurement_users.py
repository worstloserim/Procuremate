"""P1.7: GET /internal/procurement-users. P2P emails sourcing reminders to these people (owner decision Q6, 26 Nov)."""
import os

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text

from app.db import get_session
from app.main import app
from app.services.admin_service import create_user, revoke_role

PW = "Sahi-Password-12345"
KEY = {"X-Service-Key": os.environ["INTERNAL_SERVICE_KEY"]}   # the test value set in conftest.py


@pytest_asyncio.fixture
async def client(session):
    async def same_session():
        yield session

    app.dependency_overrides[get_session] = same_session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def person(session, name, *roles):
    return await create_user(session, email=f"{name}.pu@company.com", full_name=name.title(),
                             password=PW, role_keys=list(roles))


@pytest.mark.asyncio
async def test_procurement_users_needs_the_service_key(client):
    assert (await client.get("/internal/procurement-users")).status_code == 403
    assert (await client.get("/internal/procurement-users", headers={"X-Service-Key": "wrong"})).status_code == 403


@pytest.mark.asyncio
async def test_procurement_users_lists_only_active_procurement(client, session):
    admin = await person(session, "dina", "data_admin")
    priya = await person(session, "priya", "employee", "procurement")
    revoked = await person(session, "rohit", "employee", "procurement")
    disabled = await person(session, "dev", "employee", "procurement")
    plain = await person(session, "ravi", "employee")
    await revoke_role(session, revoked.id, "procurement", admin.id)
    await session.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": disabled.id})
    await session.flush()

    r = await client.get("/internal/procurement-users", headers=KEY)
    assert r.status_code == 200
    people = r.json()["procurement_users"]
    ids = {p["id"] for p in people}
    assert str(priya.id) in ids
    for left_out in (revoked, disabled, plain, admin):
        assert str(left_out.id) not in ids
    assert next(p for p in people if p["id"] == str(priya.id)) == {
        "id": str(priya.id), "full_name": "Priya", "email": "priya.pu@company.com"}
