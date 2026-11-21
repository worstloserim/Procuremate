from fastapi.testclient import TestClient

from app.main import app


def test_admin_page_is_removed():
    # The backend serves only the API; the old HTML admin page is gone.
    assert TestClient(app).get("/admin").status_code == 404
