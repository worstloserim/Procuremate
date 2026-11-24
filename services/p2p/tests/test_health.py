from fastapi.testclient import TestClient

from app.main import app


def test_health_live_and_ready():
    with TestClient(app) as client:
        live = client.get("/health/live")
        assert live.status_code == 200 and live.json() == {"status": "alive"}

        ready = client.get("/health/ready")   # pings the real ff_p2p_db
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready", "checks": {"database": "ok"}}


def test_metrics_and_title():
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 200
        assert client.get("/openapi.json").json()["info"]["title"] == "p2p"   # start_demo.ps1 checks this


def test_no_cors_headers():
    # DESIGN.md: no CORS, the frontend goes through the Vite proxy / Nginx
    with TestClient(app) as client:
        r = client.get("/health/live", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in r.headers
