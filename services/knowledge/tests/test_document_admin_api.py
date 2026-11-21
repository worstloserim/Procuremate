import uuid

import pytest
from fastapi.testclient import TestClient
from ff_auth import RoleGrant, UserPrincipal

from app.core.auth import auth
from app.main import app

DOC = uuid.uuid4()


def principal(*roles):
    return UserPrincipal(uuid.uuid4(), "t@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "t")


@pytest.fixture
def client_as():
    def make(*roles):
        app.dependency_overrides[auth.current_user] = lambda: principal(*roles)
        return TestClient(app)
    yield make
    app.dependency_overrides.clear()


@pytest.mark.parametrize("method,path", [
    ("post", f"/documents/{DOC}/retire"),
    ("post", f"/documents/{DOC}/restore"),
    ("get", f"/documents/{DOC}"),
    ("post", f"/documents/{DOC}/versions/{uuid.uuid4()}/reprocess"),
])
def test_employee_cannot_manage_documents(client_as, method, path):
    assert getattr(client_as("employee"), method)(path).status_code == 403


def test_employee_cannot_change_access(client_as):
    r = client_as("employee").put(f"/documents/{DOC}/access", json={"roles": ["employee"]})
    assert r.status_code == 403


def test_employee_cannot_upload_a_new_version(client_as):
    r = client_as("employee").post(f"/documents/{DOC}/versions",
                                   files={"file": ("p.md", b"# x", "text/markdown")})
    assert r.status_code == 403
