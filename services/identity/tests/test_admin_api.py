import uuid

import pytest
from fastapi.testclient import TestClient
from ff_auth import RoleGrant, UserPrincipal

from app.core.local_auth import auth
from app.main import app


def principal(*roles):
    return UserPrincipal(uuid.uuid4(), "t@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "t")


@pytest.fixture
def client_as():
    def make(*roles):
        app.dependency_overrides[auth.current_user] = lambda: principal(*roles)
        return TestClient(app)
    yield make
    app.dependency_overrides.clear()


def test_admin_api_needs_a_token():
    assert TestClient(app).get("/admin/users").status_code == 401


def test_employee_cannot_use_admin_api(client_as):
    r = client_as("employee").get("/admin/users")
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_users_me_needs_a_token():
    assert TestClient(app).get("/users/me").status_code == 401
