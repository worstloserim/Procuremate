"""Opt-in live check of the classify prompt against the real light model (owner decision 2 Dec).

Skipped unless CHAT_LIVE_LLM=1. Run inside services\\chat:
    $env:CHAT_LIVE_LLM = "1"; python -m pytest -s tests/test_classify_live.py; Remove-Item Env:CHAT_LIVE_LLM

It calls the provider exactly as the chat does (the key comes from settings, as in the app). It prints ONLY the
four intent labels; it never prints or logs the key, the prompt or the model's raw text. On a provider error only
the error's type name is shown. No usage context is set, so no llm_usage row is written (nothing in the dev DB).
"""
import logging
import os

import pytest

QUESTIONS = [
    ("agar m 7 bje se phle cab kru toh kya company ki taraf se ho jaygi?", "finance_question"),
    ("mujhe mumbai office jana h 2 din k liye hotel m kitne rupee ki booking allowed h", "finance_question"),
    ("m agr cash m bill lu toh kesa bill hona chahiye gst wala?", "finance_question"),
    ("aaj cricket score kya hai?", "out_of_scope"),
]

pytestmark = pytest.mark.skipif(os.environ.get("CHAT_LIVE_LLM") != "1",
                                reason="live model test: set CHAT_LIVE_LLM=1 to run it")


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
    labels = []
    for question, _ in QUESTIONS:
        try:
            update = await pipe.classify({"clean_question": question, "principal": person("employee"),
                                          "history": []})
        except Exception as error:                                  # never the message: it could echo details
            pytest.fail(f"provider error: {type(error).__name__}")
        labels.append(update.get("intent_label") or update.get("status"))
    print("\nclassify labels:", labels)
    assert labels == [expected for _, expected in QUESTIONS]
