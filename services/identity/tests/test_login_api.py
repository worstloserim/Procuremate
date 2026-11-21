from sqlalchemy.exc import OperationalError

from app.services import auth_service
from app.services.auth_service import InvalidCredentials
from app.services.token_service import TokenPair

GOOD = {"email": "ravi@company.com", "password": "Sahi-Password-12345"}


def test_login_returns_the_token_pair(client, monkeypatch):
    seen = {}

    async def fake_login(session, email, password):
        seen.update(email=email, password=password)
        return TokenPair(access_token="access.jwt", refresh_token="refresh-raw", expires_in=900)

    monkeypatch.setattr(auth_service, "login", fake_login)
    response = client.post("/auth/login", json=GOOD)

    assert response.status_code == 200
    assert response.json() == {
        "access_token": "access.jwt", "refresh_token": "refresh-raw", "expires_in": 900
    }
    assert response.headers["cache-control"] == "no-store"
    assert seen == GOOD  # route ne sahi cheez aage di


def test_wrong_credentials_give_401_in_the_design_shape(client, monkeypatch):
    async def fake_login(session, email, password):
        raise InvalidCredentials()

    monkeypatch.setattr(auth_service, "login", fake_login)
    response = client.post("/auth/login", json=GOOD)

    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "invalid_credentials"
    assert "locked for 15 minutes" in body["message"]
    assert body["request_id"] == response.headers["x-request-id"]  # logs se jod sakte hain


def test_database_down_gives_503(client, monkeypatch):
    async def fake_login(session, email, password):
        raise OperationalError("SELECT 1", {}, Exception("password=admin host=10.0.0.5"))

    monkeypatch.setattr(auth_service, "login", fake_login)
    response = client.post("/auth/login", json=GOOD)

    assert response.status_code == 503
    assert response.json()["code"] == "service_unavailable"
    assert "admin" not in response.text  # DB ki detail user tak nahi


def test_bad_input_never_reaches_the_login_logic(client, monkeypatch):
    called = []

    async def fake_login(session, email, password):
        called.append(True)

    monkeypatch.setattr(auth_service, "login", fake_login)
    assert client.post("/auth/login", json={"email": "ravi@company.com"}).status_code == 422
    huge = {"email": "ravi@company.com", "password": "x" * 300}
    assert client.post("/auth/login", json=huge).status_code == 422
    assert called == []  # chowkidaar ne darwaze pe hi rok diya