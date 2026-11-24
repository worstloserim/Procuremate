"""Owner check for Batch P1.5: the PII masking in the model-call middleware (and in the input guard, which
masks the question before it is stored) must not hide the values the Request agent needs to read: project and
task codes, RT numbers, quantities and dates. Real PII (PAN, Aadhaar, employee code, email, phone) stays masked."""
from datetime import date

import pytest

from app.llm.provider import LLMClient
from app.llm.usage import Usage
from app.pipeline import p2p_extract
from app.pipeline.guards import InputGuard
from app.settings import get_settings

KEEP = ["PRJ-101", "T01", "RT0000001", "PT0000002", "IT001", "2026-12-15", "15/12/2026", "15 Dec",
        "2 laptops", "quantity 25", "1.5 kg", "300 chairs", "PR4F2A1B", "TA3C9D2"]
MASK = ["ABCDE1234F", "1234 5678 9012", "EMP12345", "ravi.kumar@company.com", "9876543210"]
MESSAGE = ("Order 2 laptops, quantity 25 and 1.5 kg cable, 300 chairs, by 2026-12-15 (15/12/2026, 15 Dec) on project "
           "PRJ-101 task T01, also PR4F2A1B / TA3C9D2, item IT001, see RT0000001 and PT0000002. "
           "My PAN ABCDE1234F, Aadhaar 1234 5678 9012, code EMP12345, mail ravi.kumar@company.com, phone 9876543210.")


def guard() -> InputGuard:
    return InputGuard(get_settings().guard_rules_path)


def test_input_guard_passes_the_message_and_keeps_p2p_values_readable():
    result = guard().check(MESSAGE)
    assert result.passed, result.reason_code            # no value is mistaken for a secret (card number...)
    for value in KEEP:
        assert value in result.sanitized_text, value
    for value in MASK:
        assert value not in result.sanitized_text, value


@pytest.mark.asyncio
async def test_extraction_prompt_reaches_the_model_with_p2p_values_and_without_pii(monkeypatch):
    client = LLMClient(guard())
    seen = []

    async def fake_groq(model, messages, json_mode, max_tokens):
        seen.append(messages)
        return '{"intent": "continue"}', Usage(10, 5, 15, 0)

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    facts = await p2p_extract.extract(client, MESSAGE, step="need_codes", options=None, today=date(2026, 11, 24))
    assert facts is not None
    sent = seen[0][-1]["content"]                       # the employee's words, after the middleware
    for value in KEEP:
        assert value in sent, value
    for value in MASK:
        assert value not in sent, value
    assert "[PHONE]" in sent and "[EMAIL]" in sent and "[ID]" in sent
