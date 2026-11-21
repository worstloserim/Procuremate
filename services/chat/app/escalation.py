"""Escalation: offer, then confirm (design: Chat > Escalation).

The pipeline run ends with its normal status. If that status means "the bot could not answer",
the reply offers a finance support agent. Nothing is sent until the employee confirms.
"""
from datetime import datetime, timedelta

OFFER = " Would you like me to send this question to a finance support agent? They will reply in this chat."
MESSAGES = {
    "insufficient_evidence": "I couldn't find a reliable answer in the finance documents you can access." + OFFER,
    "validation_failed": "I couldn't write an answer that I can fully back with the documents." + OFFER,
    "llm_unavailable": "The assistant can't answer right now." + OFFER,
    "knowledge_unavailable": "The finance documents can't be searched right now." + OFFER,
    "user_requested": "Sure, a finance support person can help with this." + OFFER,
}


def escalation_reason(result: dict) -> str | None:
    """Which reason (design names) this outcome gives for an offer, or None for no offer."""
    status, reason = result.get("status"), result.get("reason") or ""
    if status == "NEEDS_HUMAN":
        return "user_requested"
    if status == "NO_EVIDENCE":
        if not reason or reason.startswith("BEST_SCORE") or reason == "MODEL_NOT_FOUND":
            return "insufficient_evidence"
        return "validation_failed"            # output validation stopped the answer
    if status == "SERVICE_ERROR":
        return {"KNOWLEDGE_UNAVAILABLE": "knowledge_unavailable", "LLM_UNAVAILABLE": "llm_unavailable"}.get(reason)
    return None                               # answered, blocked, out of scope, greeting: no offer


def offer_expires(now: datetime, hours: int) -> datetime:
    return now + timedelta(hours=hours)
