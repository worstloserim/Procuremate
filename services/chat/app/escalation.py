"""Escalation: offer, then confirm (design: Chat > Escalation).

The pipeline run ends with its normal status. If that status means "the bot could not answer",
the reply offers a finance support agent. Nothing is sent until the employee confirms.
"""
from datetime import datetime, timedelta

from app import texts

REASONS = ("insufficient_evidence", "validation_failed", "llm_unavailable", "knowledge_unavailable", "user_requested")


def message(reason: str, language: str | None = "en") -> str:
    """The offer text in the employee's language (owner decision 2 Dec; texts in app/texts.py, keys esc.*)."""
    lang = texts.norm(language)
    return texts.say(f"esc.{reason}", lang=lang) + texts.say("esc.offer", lang=lang)


OFFER = texts.say("esc.offer", lang="en")
MESSAGES = {reason: message(reason, "en") for reason in REASONS}     # English, as before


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
