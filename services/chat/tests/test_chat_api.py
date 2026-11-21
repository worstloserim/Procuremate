from fastapi.testclient import TestClient

from app.main import app


def test_chat_endpoints_need_a_token():
    client = TestClient(app)
    assert client.get("/v1/conversations").status_code == 401
    assert client.post("/v1/chat", json={"message": "hi"}).status_code == 401
    assert client.post("/v1/messages/00000000-0000-0000-0000-000000000000/feedback",
                       json={"rating": "up"}).status_code == 401


def test_demo_page_is_removed():
    assert TestClient(app).get("/demo").status_code == 404
