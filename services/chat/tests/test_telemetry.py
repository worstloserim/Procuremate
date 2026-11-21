import logging

from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.core.telemetry import LogMetricsHandler, SecretMaskingFilter, mask
from app.main import app


def sample(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_mask_removes_secrets():
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlLXZhbHVlLWhlcmU"
    assert jwt not in mask(f"token {jwt}")
    assert "abc.def.ghi" not in mask("Authorization: Bearer abc.def.ghi")
    assert "gsk_" in mask("key gsk_ABCDEFGHIJKLMNOPQRST1234") and "QRST" not in mask("gsk_ABCDEFGHIJKLMNOPQRST1234")
    assert mask('{"password": "S3cret-pass!"}') == '{"password": "***"}'
    assert mask("postgresql+asyncpg://ff_chat:pa55word@localhost/ff_chat_db") == \
        "postgresql+asyncpg://ff_chat:***@localhost/ff_chat_db"
    assert mask("What is the travel limit for 5000 rupees?") == "What is the travel limit for 5000 rupees?"


def test_filter_masks_message_and_extra_fields():
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "login with %s", ("password=hunter2hunter2",), None)
    record.password = "hunter2hunter2"
    record.detail = {"refresh_token": "abc", "note": "Bearer xyz"}
    SecretMaskingFilter().filter(record)
    assert record.getMessage() == "login with password=***"
    assert record.password == "***"
    assert record.detail == {"refresh_token": "***", "note": "Bearer ***"}


def test_log_events_become_metrics():
    handler = LogMetricsHandler()
    before = sample("ff_pipeline_step_total", step="unit_step", result="ANSWERED")
    rec = logging.LogRecord("chat.pipeline", logging.INFO, __file__, 1, "pipeline_step", None, None)
    rec.step, rec.ms, rec.result = "unit_step", 120, "ANSWERED"
    handler.emit(rec)
    assert sample("ff_pipeline_step_total", step="unit_step", result="ANSWERED") == before + 1

    before = sample("ff_llm_tokens_total", model="unit-model", kind="input")
    rec = logging.LogRecord("chat.llm", logging.INFO, __file__, 1, "llm_call", None, None)
    rec.provider, rec.model, rec.latency_ms, rec.input_tokens, rec.output_tokens = "groq", "unit-model", 900, 40, 10
    handler.emit(rec)
    assert sample("ff_llm_tokens_total", model="unit-model", kind="input") == before + 40
    assert sample("ff_llm_calls_total", provider="groq", model="unit-model", outcome="ok") >= 1


def test_http_requests_are_counted_by_route_template():
    labels = {"method": "GET", "route": "/v1/conversations", "status": "401"}
    before = sample("ff_api_requests_total", **labels)
    TestClient(app).get("/v1/conversations")
    assert sample("ff_api_requests_total", **labels) == before + 1


def test_metrics_endpoint_shows_our_metrics():
    body = TestClient(app).get("/metrics").text
    assert "ff_api_requests_total" in body and "ff_pipeline_step_seconds" in body
