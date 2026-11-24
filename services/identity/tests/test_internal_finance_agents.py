"""P1.3c: GET /internal/finance-agents and is_finance_agent in /internal/users/{id}/hierarchy.
P2P stores only the Identity id of each finance agent and checks the role here (fail closed)."""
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
    return await create_user(session, email=f"{name}.fa@company.com", full_name=name.title(),
                             password=PW, role_keys=list(roles))


@pytest.mark.asyncio
async def test_finance_agents_needs_the_service_key(client):
    assert (await client.get("/internal/finance-agents")).status_code == 403
    assert (await client.get("/internal/finance-agents", headers={"X-Service-Key": "wrong"})).status_code == 403


@pytest.mark.asyncio
async def test_finance_agents_lists_only_active_agents(client, session):
    admin = await person(session, "dina", "data_admin")
    anita = await person(session, "anita", "employee", "finance_support_agent")
    revoked = await person(session, "rohit", "employee", "finance_support_agent")
    expired = await person(session, "esha", "employee", "finance_support_agent")
    disabled = await person(session, "dev", "employee", "finance_support_agent")
    plain = await person(session, "ravi", "employee")
    await revoke_role(session, revoked.id, "finance_support_agent", admin.id)
    await session.execute(text(
        "UPDATE user_roles SET assigned_at = now() - interval '2 days', expires_at = now() - interval '1 day' "
        "WHERE user_id = :id AND role_id = (SELECT id FROM roles WHERE role_key = 'finance_support_agent')"),
        {"id": expired.id})
    await session.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": disabled.id})
    await session.flush()

    r = await client.get("/internal/finance-agents", headers=KEY)
    assert r.status_code == 200
    agents = r.json()["finance_agents"]
    ids = {a["id"] for a in agents}
    assert str(anita.id) in ids
    for left_out in (revoked, expired, disabled, plain, admin):
        assert str(left_out.id) not in ids
    assert next(a for a in agents if a["id"] == str(anita.id)) == {
        "id": str(anita.id), "full_name": "Anita", "email": "anita.fa@company.com"}


@pytest.mark.asyncio
async def test_hierarchy_says_is_finance_agent(client, session):
    anita = await person(session, "anita", "employee", "finance_support_agent")
    ravi = await person(session, "ravi", "employee")
    yes = (await client.get(f"/internal/users/{anita.id}/hierarchy", headers=KEY)).json()
    no = (await client.get(f"/internal/users/{ravi.id}/hierarchy", headers=KEY)).json()
    assert yes["is_finance_agent"] is True and no["is_finance_agent"] is False
    assert "is_partner" in yes                                  # old fields are still there
