import uuid

import pytest
from fastapi.testclient import TestClient
from ff_auth import RoleGrant, UserPrincipal

from app.core.auth import auth
from app.main import app


def principal(*roles: str) -> UserPrincipal:
    return UserPrincipal(
        uuid.uuid4(), "test@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "token"
    )


@pytest.fixture
def client_as():
    def make(*roles: str) -> TestClient:
        app.dependency_overrides[auth.current_user] = lambda: principal(*roles)  # nakli login
        return TestClient(app)

    yield make
    app.dependency_overrides.clear()


def test_upload_needs_a_token():
    r = TestClient(app).post("/documents", data={"title": "x"},
                             files={"file": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 401


def test_employee_cannot_upload(client_as):
    r = client_as("employee").post("/documents", data={"title": "x"},
                                   files={"file": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 403


def test_unsupported_file_type_is_refused(client_as):
    r = client_as("knowledge_admin").post("/documents", data={"title": "x"},
                                          files={"file": ("tool.exe", b"MZ...", "application/octet-stream")})
    assert r.status_code == 415
    assert r.json()["code"] == "unsupported_file"


def test_fake_pdf_is_refused(client_as):
    r = client_as("knowledge_admin").post("/documents", data={"title": "x"},
                                          files={"file": ("policy.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 415
