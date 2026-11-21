from fastapi.testclient import TestClient

from app.escalation import MESSAGES, escalation_reason
from app.main import app


def test_offer_only_when_the_bot_could_not_answer():
    assert escalation_reason({"status": "NO_EVIDENCE", "reason": "BEST_SCORE_0.41"}) == "insufficient_evidence"
    assert escalation_reason({"status": "NO_EVIDENCE", "reason": "MODEL_NOT_FOUND"}) == "insufficient_evidence"
    assert escalation_reason({"status": "NO_EVIDENCE", "reason": "NUMBER_NOT_IN_SOURCES"}) == "validation_failed"
    assert escalation_reason({"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE"}) == "llm_unavailable"
    assert escalation_reason({"status": "SERVICE_ERROR", "reason": "KNOWLEDGE_UNAVAILABLE"}) == "knowledge_unavailable"
    assert escalation_reason({"status": "NEEDS_HUMAN"}) == "user_requested"
    for status in ("ANSWERED", "BLOCKED_INPUT", "OUT_OF_SCOPE", "GREETING"):
        assert escalation_reason({"status": status}) is None   # no offer: answered or refused on purpose
    assert all("finance support agent" in text for text in MESSAGES.values())


def test_escalate_needs_a_token():
    assert TestClient(app).post("/v1/chat/abc/escalate").status_code == 401
