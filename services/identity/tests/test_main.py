

import app.main as main_module
from app.main import app





def test_live_says_alive(client):
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


def test_ready_when_database_is_up(client):
    # Asli Postgres se SELECT 1 chalega (Postgres chalu hona chahiye).
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok"}}


def test_ready_is_503_when_database_is_down(client, monkeypatch):
    # Nakli ping: hamesha fail. Error mein jaan-boojh ke "secret" jaisi cheezein.
    async def broken_ping(db_engine):
        raise ConnectionError("password=admin host=10.0.0.5")

    monkeypatch.setattr(main_module, "ping_database", broken_ping)

    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "checks": {"database": "failing"}}
    # Error ki detail kabhi jawab mein nahi jaani chahiye.
    assert "admin" not in response.text
    assert "10.0.0.5" not in response.text