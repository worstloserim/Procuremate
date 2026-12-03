"""Opt-in live check of the classify prompt against the real light model (owner decisions 2 and 3 Dec).

Skipped unless CHAT_LIVE_LLM=1. Run inside services\\chat:
    $env:CHAT_LIVE_LLM = "1"; python -m pytest -s tests/test_classify_live.py; Remove-Item Env:CHAT_LIVE_LLM

It calls the provider exactly as the chat does (the key comes from settings, as in the app). It prints ONLY the
intent labels (raw and effective), the raw/effective mismatches and the language of the last question; it never
prints or logs the key, the prompt or the model's raw text. On a provider error only the error's type name is shown.
No usage context is set, so no llm_usage row is written (nothing in the dev DB).

Effective label (owner decision 3 Dec) = what the user really gets: a purchase_request that the purchase node's
safety net (hinglish.not_a_purchase) turns into a finance question counts as finance_question. The raw labels are
still printed, so a wobbling model stays visible. Questions are 2 seconds apart (Groq per-minute limit); a
SERVICE_ERROR fails with a plain rate-limit message instead of a label diff.
"""
import asyncio
import logging
import os

import pytest

from app.pipeline import hinglish

QUESTIONS = [
    ("agar m 7 bje se phle cab kru toh kya company ki taraf se ho jaygi?", "finance_question"),
    ("mujhe mumbai office jana h 2 din k liye hotel m kitne rupee ki booking allowed h", "finance_question"),
    ("m agr cash m bill lu toh kesa bill hona chahiye gst wala?", "finance_question"),
    ("aaj cricket score kya hai?", "out_of_scope"),
    # owner decisions 2 Dec: bookings, food and personal requests are policy questions, not purchases
    ("mujhe mere friend k liye ticket book krni toh kya m kr skta hu", "finance_question"),
    ("m train ki ticket ki baat kr rha hu", "finance_question"),
    ("Delhi ki flight book kar do", "finance_question"),
    ("airport ke liye cab book kar do", "finance_question"),
    ("team lunch order karna h", "finance_question"),
    ("pizza order kar do mere liye", "finance_question"),
    ("hotel booking kaise karu", "finance_question"),
    ("mujhe 2 laptop chahiye", "purchase_request"),
    ("office ka AC repair karwana h", "purchase_request"),
    ("I need a printer", "purchase_request"),
    ("aaj cricket score kya hai", "out_of_scope"),          # no question mark; must be Hinglish (checked below)
]
PAUSE_SECONDS = 2
RATE_LIMIT_MESSAGE = "provider error (probably rate limit): wait a minute and run again"

live = pytest.mark.skipif(os.environ.get("CHAT_LIVE_LLM") != "1",
                          reason="live model test: set CHAT_LIVE_LLM=1 to run it")


def effective_label(question: str, label: str | None) -> str | None:
    """What the user really gets: the purchase node sends a non-purchase (ticket, hotel, cab, food, personal) on as
    a finance question (graph purchase -> contextualize), so that purchase_request counts as finance_question."""
    if label == "purchase_request" and hinglish.not_a_purchase(question):
        return "finance_question"
    return label


def test_effective_label_follows_the_purchase_safety_net():
    """Offline (always runs): the rule the live test asserts on."""
    assert effective_label("team lunch order karna h", "purchase_request") == "finance_question"
    assert effective_label("team lunch order karna h", "finance_question") == "finance_question"
    assert effective_label("mujhe 2 laptop chahiye", "purchase_request") == "purchase_request"
    assert effective_label("ticket raise kar do, laptop chahiye", "purchase_request") == "purchase_request"
    assert effective_label("aaj cricket score kya hai", "out_of_scope") == "out_of_scope"
    assert effective_label("anything", "SERVICE_ERROR") == "SERVICE_ERROR"


@live
@pytest.mark.asyncio
async def test_classify_labels_with_the_real_model():
    for name in ("httpx", "httpcore", "groq", "chat.llm", "chat.usage"):     # no request lines in the output
        logging.getLogger(name).setLevel(logging.ERROR)
    from app.llm.provider import LLMClient
    from app.pipeline.graph import ChatPipeline
    from app.pipeline.guards import InputGuard
    from app.settings import get_settings
    from tests.test_pipeline import FakeKnowledge, MemoryCache, person

    s = get_settings()
    guard = InputGuard(s.guard_rules_path)
    pipe = ChatPipeline(settings=s, llm=LLMClient(guard), knowledge=FakeKnowledge(), cache=MemoryCache(),
                        guard=guard)
    raw, languages = [], []
    for n, (question, _) in enumerate(QUESTIONS):
        if n:
            await asyncio.sleep(PAUSE_SECONDS)                      # stay under the provider's per-minute limit
        try:
            update = await pipe.classify({"clean_question": question, "principal": person("employee"),
                                          "history": []})
        except Exception as error:                                  # never the message: it could echo details
            pytest.fail(f"provider error: {type(error).__name__}")
        raw.append(update.get("intent_label") or update.get("status"))
        languages.append(update.get("language"))
    effective = [effective_label(q, label) for (q, _), label in zip(QUESTIONS, raw)]
    print("\nraw labels:      ", raw)
    print("effective labels:", effective)
    for i, (r, e) in enumerate(zip(raw, effective)):
        if r != e:
            print(f"  wobble at index {i}: raw {r} -> effective {e} (caught by the purchase safety net)")
    print("language of the last question:", languages[-1])
    if "SERVICE_ERROR" in raw:
        pytest.fail(RATE_LIMIT_MESSAGE)
    assert effective == [expected for _, expected in QUESTIONS]
    assert languages[-1] == "hinglish"                             # "aaj cricket score kya hai" (fallback included)
