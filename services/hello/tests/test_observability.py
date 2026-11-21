import io
import json
import logging

from fastapi.testclient import TestClient
from ff_observability.logging_setup import JsonFormatter

from app.main import app

client = TestClient(app)


def test_new_request_id_is_returned():
    response = client.get("/hello")
    assert response.status_code == 200
    assert len(response.headers["x-request-id"]) == 32


def test_incoming_request_id_is_kept():
    response = client.get("/hello", headers={"X-Request-ID": "my-own-id-12345"})
    assert response.headers["x-request-id"] == "my-own-id-12345"


def test_bad_incoming_request_id_is_replaced():
    response = client.get("/hello", headers={"X-Request-ID": "bad id with spaces!"})
    assert response.headers["x-request-id"] != "bad id with spaces!"


def test_request_id_appears_in_log_lines():
    # Catch the log lines in memory so we can read them.
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter("hello"))
    logging.getLogger().addHandler(handler)
    try:
        client.get("/hello", headers={"X-Request-ID": "log-check-12345"})
    finally:
        logging.getLogger().removeHandler(handler)

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    by_event = {line["event"]: line for line in lines}
    # The route's own log line and the middleware's line share the same ticket.
    assert by_event["hello_called"]["request_id"] == "log-check-12345"
    assert by_event["request_finished"]["request_id"] == "log-check-12345"
    assert by_event["request_finished"]["path"] == "/hello"


def test_health_endpoints():
    assert client.get("/health/live").json() == {"status": "alive"}
    assert client.get("/health/ready").status_code == 200


def test_metrics_endpoint_has_our_metrics():
    client.get("/hello")
    assert "ff_http_requests_total" in client.get("/metrics").text