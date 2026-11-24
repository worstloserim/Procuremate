"""Hierarchy APIs: PUT /admin/users/{id}/hierarchy, GET /users/me, GET /internal/users/{id}/hierarchy.

The app uses the test's rolled-back session (get_session override), so nothing stays in the database.
"""
import os
import uuid

import httpx
import pytest
import pytest_asyncio
from ff_auth import RoleGrant, UserPrincipal
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.local_auth import auth
from app.db import get_session
from app.main import app
from app.services.admin_service import create_user, revoke_role

PW = "Sahi-Password-12345"
TEST_SERVICE_KEY = os.environ["INTERNAL_SERVICE_KEY"]  # the test value set in conftest.py


def principal(user_id, *roles):
    return UserPrincipal(user_id, "t@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "t")


@pytest_asyncio.fixture
async def api(session):
    """api(user_id, *roles) -> async client signed in as that user."""
    async def same_session():
        yield session

    app.dependency_overrides[get_session] = same_session
    clients = []

    def make(user_id=None, *roles):
        if user_id is not None:
            app.dependency_overrides[auth.current_user] = lambda: principal(user_id, *roles)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def team(session):
    async def person(name, *roles):
        return await create_user(session, email=f"{name}.api@company.com", full_name=name.title(),
                                 password=PW, role_keys=list(roles))
    return {
        "data_admin": await person("dina", "data_admin"),
        "partner": await person("priya", "employee", "partner"),
        "manager": await person("mohan", "employee"),
        "ravi": await person("ravi", "employee"),
    }


def body(team):
    return {"reporting_manager_id": str(team["manager"].id), "reporting_partner_id": str(team["partner"].id)}


def test_hierarchy_put_needs_a_token():
    r = TestClient(app).put(f"/admin/users/{uuid.uuid4()}/hierarchy", json={})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_employee_cannot_edit_hierarchy(api, team):
    client = api(team["manager"].id, "employee")
    r = await client.put(f"/admin/users/{team['ravi'].id}/hierarchy", json=body(team))
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["data_admin", "finance_admin"])
async def test_data_admin_and_finance_admin_can_edit(api, team, role):
    client = api(team["data_admin"].id, role)
    r = await client.put(f"/admin/users/{team['ravi'].id}/hierarchy", json=body(team))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["reporting_manager"]["full_name"] == "Mohan"
    assert data["reporting_partner_id"] == str(team["partner"].id)


@pytest.mark.asyncio
async def test_left_out_field_is_kept_and_null_clears(api, team):
    client = api(team["data_admin"].id, "data_admin")
    url = f"/admin/users/{team['ravi'].id}/hierarchy"
    await client.put(url, json=body(team))
    r = await client.put(url, json={"reporting_manager_id": None})
    assert r.json()["reporting_manager_id"] is None
    assert r.json()["reporting_partner_id"] == str(team["partner"].id)


@pytest.mark.asyncio
async def test_nobody_edits_their_own_hierarchy(api, team):
    client = api(team["data_admin"].id, "data_admin")
    r = await client.put(f"/admin/users/{team['data_admin'].id}/hierarchy", json=body(team))
    assert r.status_code == 403 and r.json()["code"] == "self_edit_forbidden"


@pytest.mark.asyncio
async def test_rule_errors_come_back_as_422(api, team):
    client = api(team["data_admin"].id, "data_admin")
    r = await client.put(f"/admin/users/{team['ravi'].id}/hierarchy",
                         json={"reporting_partner_id": str(team["manager"].id)})
    assert r.status_code == 422 and r.json()["code"] == "not_a_partner"


@pytest.mark.asyncio
async def test_users_me_shows_manager_and_partner(api, team):
    await api(team["data_admin"].id, "data_admin").put(
        f"/admin/users/{team['ravi'].id}/hierarchy", json=body(team))
    r = await api(team["ravi"].id, "employee").get("/users/me")
    assert r.status_code == 200
    me = r.json()
    assert me["reporting_manager"] == {"id": str(team["manager"].id), "full_name": "Mohan",
                                       "email": "mohan.api@company.com"}
    assert me["reporting_partner"]["full_name"] == "Priya" and me["is_partner"] is False


@pytest.mark.asyncio
async def test_internal_hierarchy_needs_the_service_key(api, team):
    client = api()
    url = f"/internal/users/{team['ravi'].id}/hierarchy"
    assert (await client.get(url)).status_code == 403
    assert (await client.get(url, headers={"X-Service-Key": "wrong"})).status_code == 403
    ok = await client.get(url, headers={"X-Service-Key": TEST_SERVICE_KEY})
    assert ok.status_code == 200
    assert ok.json()["user_id"] == str(team["ravi"].id) and ok.json()["is_active"] is True
    missing = await client.get(f"/internal/users/{uuid.uuid4()}/hierarchy",
                               headers={"X-Service-Key": TEST_SERVICE_KEY})
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_internal_partners_needs_the_service_key(api):
    client = api()
    assert (await client.get("/internal/partners")).status_code == 403
    assert (await client.get("/internal/partners", headers={"X-Service-Key": "wrong"})).status_code == 403


@pytest.mark.asyncio
async def test_internal_partners_lists_only_active_partners(api, team, session):
    async def partner(name):
        return await create_user(session, email=f"{name}.p@company.com", full_name=name.title(),
                                 password=PW, role_keys=["employee", "partner"])
    revoked, expired, disabled = await partner("rekha"), await partner("esha"), await partner("dev")
    await revoke_role(session, revoked.id, "partner", team["data_admin"].id)
    await session.execute(text(
        "UPDATE user_roles SET assigned_at = now() - interval '2 days', expires_at = now() - interval '1 day' "
        "WHERE user_id = :id AND role_id = (SELECT id FROM roles WHERE role_key = 'partner')"), {"id": expired.id})
    await session.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": disabled.id})
    await session.flush()

    r = await api().get("/internal/partners", headers={"X-Service-Key": TEST_SERVICE_KEY})
    assert r.status_code == 200
    ids = {p["id"] for p in r.json()["partners"]}
    assert str(team["partner"].id) in ids                       # Priya: active partner
    for left_out in (revoked, expired, disabled, team["ravi"], team["data_admin"]):
        assert str(left_out.id) not in ids
    priya = next(p for p in r.json()["partners"] if p["id"] == str(team["partner"].id))
    assert priya == {"id": str(team["partner"].id), "full_name": "Priya", "email": "priya.api@company.com"}
