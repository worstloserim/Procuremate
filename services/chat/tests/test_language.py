"""Reply language, digits rule, no totals, cache key with the language, classify prompt (owner decisions 2 Dec).
Fake model and fake neighbours: no Groq, no Knowledge, no P2P, nothing in the dev DB."""
import json
import string
import uuid

import pytest

from app import escalation, texts
from app.cache.answer_cache import cache_key
from app.llm.provider import LLMResult
from app.pipeline import p2p_agent, prompts
from app.pipeline.graph import ChatPipeline
from app.pipeline.guards import InputGuard
from app.pipeline.validate import validate_answer
from app.settings import get_settings
from tests.test_pipeline import CHUNK, FakeKnowledge, MemoryCache, person
from tests.test_purchase_flow import FakeP2P, ScriptLLM, make as make_purchase

HINGLISH_Q = "mumbai m hotel ki limit kitni h?"
ENGLISH_Q = "What is the hotel limit in Mumbai?"
ANSWER = "In metro cities the hotel limit is Rs 6,500 per night [S1]."


class LangLLM:
    """classify answers with the language of the message; records every system prompt by kind."""

    def __init__(self, answer=ANSWER, language_for=None, intent="finance_question"):
        self.answer, self.intent = answer, intent
        self.language_for = language_for or {HINGLISH_Q: "hinglish"}
        self.systems: dict[str, list[str]] = {"classify": [], "rewrite": [], "answer": []}
        self.rewrite_inputs: list[str] = []

    async def complete(self, messages, *, tier="heavy", json_mode=False, max_tokens=1500, user_input=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system.startswith("You classify"):
            self.systems["classify"].append(system)
            body = {"intent": self.intent, "cacheable": True}
            if user in self.language_for:
                body["language"] = self.language_for[user]
            return LLMResult(json.dumps(body), "fake:light", 10, 5, 1)
        if system.startswith("You rewrite"):
            self.systems["rewrite"].append(system)
            self.rewrite_inputs.append(user)
            return LLMResult("What is the hotel limit in Mumbai?", "fake:light", 10, 5, 1)
        self.systems["answer"].append(system)
        return LLMResult(self.answer, "fake:heavy", 100, 20, 1)


def make(llm, knowledge=None, cache=None):
    s = get_settings()
    knowledge = knowledge or FakeKnowledge()
    return ChatPipeline(settings=s, llm=llm, knowledge=knowledge, cache=cache or MemoryCache(),
                        guard=InputGuard(s.guard_rules_path)), knowledge


# ---------------------------------------------------------------- 1. reply language
@pytest.mark.asyncio
async def test_a_hinglish_question_gets_a_hinglish_answer_prompt_and_an_english_search():
    llm = LangLLM()
    pipe, knowledge = make(llm)
    result = await pipe.run(person("employee"), HINGLISH_Q)
    assert result["language"] == "hinglish" and result["status"] == "ANSWERED"
    assert prompts.LANGUAGE_RULES["hinglish"] in llm.systems["answer"][0]
    assert "Never use Devanagari" in llm.systems["answer"][0]
    # owner decision 1: a first Hinglish message is rewritten too, and the search question is English
    assert len(llm.systems["rewrite"]) == 1 and knowledge.queries == ["What is the hotel limit in Mumbai?"]
    assert "Write the question in English" in llm.systems["rewrite"][0]


@pytest.mark.asyncio
async def test_an_english_question_gets_the_english_line_and_no_extra_rewrite():
    llm = LangLLM()
    pipe, knowledge = make(llm)
    result = await pipe.run(person("employee"), ENGLISH_Q)
    assert result["language"] == "en"
    assert prompts.LANGUAGE_RULES["en"] in llm.systems["answer"][0]
    assert llm.systems["rewrite"] == [] and knowledge.queries == [ENGLISH_Q]


@pytest.mark.parametrize("value,expected", [("hinglish", "hinglish"), ("hi", "hinglish"), ("Hindi", "hinglish"),
                                            ("en", "en"), (None, "en"), ("french", "en"), (7, "en")])
def test_a_missing_or_unknown_language_is_english(value, expected):
    assert texts.norm(value) == expected


@pytest.mark.asyncio
async def test_fixed_answers_follow_the_language():
    llm = LangLLM(intent="out_of_scope", language_for={"aaj cricket score kya hai?": "hinglish"})
    pipe, _ = make(llm)
    result = await pipe.run(person("employee"), "aaj cricket score kya hai?")
    assert result["answer"] == texts.TEXTS["chat.OUT_OF_SCOPE"]["hinglish"]
    english = await pipe.run(person("employee"), "what is the cricket score?")
    assert english["answer"] == texts.TEXTS["chat.OUT_OF_SCOPE"]["en"]


@pytest.mark.asyncio
async def test_the_escalation_offer_follows_the_language():
    llm = LangLLM()
    pipe, _ = make(llm, knowledge=FakeKnowledge(chunks=[dict(CHUNK, similarity=0.40)]))
    result = await pipe.run(person("employee"), HINGLISH_Q)
    reason = escalation.escalation_reason(result)
    assert reason == "insufficient_evidence"
    text = escalation.message(reason, result["language"])
    assert text == ("Aapke access wale finance documents mein mujhe iska pakka jawab nahi mila. Kya main yeh sawaal "
                    "finance support agent ko bhej doon? Woh isi chat mein jawab denge.")
    assert escalation.message(reason, "en") == escalation.MESSAGES[reason]   # English unchanged


@pytest.mark.asyncio
@pytest.mark.parametrize("language,expected", [
    ("en", "Sure, a finance support person can help with this. Would you like me to send this question to a finance "
           "support agent? They will reply in this chat."),
    ("hinglish", "Zaroor, finance support ka koi member isme madad kar sakta hai. Kya main yeh sawaal finance support "
                 "agent ko bhej doon? Woh isi chat mein jawab denge.")])
async def test_needs_human_gets_the_send_to_finance_support_offer(language, expected):
    question = "mujhe kisi insaan se baat karni hai" if language == "hinglish" else "I want to talk to a person"
    llm = LangLLM(intent="needs_human", language_for={question: language})
    pipe, _ = make(llm)
    result = await pipe.run(person("employee"), question)
    assert result["status"] == "NEEDS_HUMAN"
    reason = escalation.escalation_reason(result)
    assert reason == "user_requested" and escalation.message(reason, result["language"]) == expected
    all_text = json.dumps(texts.TEXTS)
    assert "not connected" not in all_text and "Kripya" not in all_text and "vyakti" not in all_text


# ---------------------------------------------------------------- purchase dialog in Hinglish
START = "mujhe 2 laptop chahiye 15 dec 2099 tak"


@pytest.mark.asyncio
async def test_the_purchase_dialog_answers_in_hinglish_and_p2p_text_stays_as_sent():
    llm = ScriptLLM({START: {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": "2099-12-15",
                             "language": "hinglish"},
                     "rhne do": {"intent": "cancel", "language": "hinglish"}},
                    {START: "purchase_request"})
    p2p = FakeP2P()
    pipe = make_purchase(llm, p2p)
    who = person("employee")
    first = await pipe.run(who, START)
    step = first["p2p_next"]
    assert step["lang"] == "hinglish" and first["language"] == "hinglish"
    assert "Please give the project code" in first["answer"]       # P2P's own estimate text: English this batch
    assert first["actions"][0]["label"] == "Request cancel karein"
    assert first["actions"][0]["reply"] == p2p_agent.CANCEL["reply"]   # the button still sends the English reply
    # a button reply (no model call) keeps the language saved on the step
    cancelled = await pipe.run(who, p2p_agent.CANCEL["reply"], p2p_step=step)
    assert cancelled["answer"] == texts.TEXTS["p.stopped"]["hinglish"]


@pytest.mark.asyncio
async def test_the_details_question_and_the_kept_reply_in_hinglish():
    llm = ScriptLLM({"mujhe laptop chahiye": {"intent": "continue", "item": "laptop", "language": "hinglish"}},
                    {"mujhe laptop chahiye": "purchase_request"})
    result = await make_purchase(llm, FakeP2P()).run(person("employee"), "mujhe laptop chahiye")
    assert result["answer"].startswith("Please quantity aur need-by date bataiye.")
    with texts.using("hinglish"):
        kept = p2p_agent.RequestAgent(None, None)._kept({"step": "need_codes", "item_name": "Laptop",
                                                         "item_code": "IT001", "quantity": "2",
                                                         "delivery_location": "Delhi", "need_by": "2026-12-11"})
    assert kept["answer"] == ("Theek hai, maine aapki request rakh li hai: 2 × Laptop (IT001), delivery Delhi mein, "
                              "need-by 11 Dec 2026. Project code aur task code kabhi bhi yahin bhej dijiye.")


def test_every_text_has_both_languages_with_the_same_placeholders():
    fields = lambda s: sorted(f for _, f, _, _ in string.Formatter().parse(s) if f)   # noqa: E731
    for key, both in texts.TEXTS.items():
        assert set(both) == set(texts.LANGUAGES), key
        assert fields(both["en"]) == fields(both["hinglish"]), key
        assert not any("ऀ" <= ch <= "ॿ" for ch in both["hinglish"]), key       # never Devanagari
    for key, both in texts.STATUS_WORDS.items():
        assert set(both) == set(texts.LANGUAGES), key


def test_english_texts_are_unchanged():
    assert p2p_agent.STOPPED == "Okay, I have stopped this purchase request. Nothing was sent for approval."
    assert escalation.OFFER == (" Would you like me to send this question to a finance support agent? They will "
                                "reply in this chat.")


# ---------------------------------------------------------------- digits, not words
SOURCES = [{"content": "The hotel limit is Rs 6,500 per night in metro cities. Meals: Rs 2,500 per day."}]


@pytest.mark.parametrize("answer", [
    "Hotel ki limit do hazaar per night hai [S1].", "Limit paanch sau hai [S1].",
    "The limit is two thousand per night [S1].", "The limit is one hundred [S1].", "Limit dhai LAKH hai [S1].",
    "Limit ek lac hai [S1].", "Limit teen crore hai [S1].", "Limit do hajar hai [S1]."])
def test_numbers_written_as_words_are_rejected(answer):
    assert validate_answer(answer, SOURCES).reason == "NUMBER_IN_WORDS"


@pytest.mark.parametrize("answer", ["Limit 5 hazaar hai [S1].", "Limit 2 lakh hai [S1]."])
def test_a_digit_with_a_number_word_is_rejected_too(answer):
    """The digit is checked first (it is not in the source); either way the answer is never shown."""
    assert validate_answer(answer, SOURCES).reason in ("UNGROUNDED_NUMBER", "NUMBER_IN_WORDS")


def test_whole_words_only_lac_inside_place_and_sau_inside_a_word():
    assert validate_answer("The place limit is Rs 6,500 per night [S1].", SOURCES).ok
    assert validate_answer("Saurabh ki hotel limit Rs 6,500 per night hai [S1].", SOURCES).ok
    assert validate_answer("Rs 6,500 per night, no sausage claims [S1].", SOURCES).ok


def test_digits_pass_and_a_word_the_source_uses_is_allowed():
    assert validate_answer("Mumbai mein hotel ki limit Rs 6,500 per night hai [S1].", SOURCES).ok
    source = [{"content": "Advance up to Rs 5,000 (Rupees Five Thousand only)."}]
    assert validate_answer("The advance is Rs 5,000 (Rupees Five Thousand only) [S1].", source).ok


def test_number_in_words_gives_the_validation_failed_offer():
    assert escalation.escalation_reason({"status": "NO_EVIDENCE", "reason": "NUMBER_IN_WORDS"}) == "validation_failed"


@pytest.mark.asyncio
async def test_an_answer_in_words_is_never_shown():
    llm = LangLLM(answer="Hotel ki limit chhe hazaar paanch sau per night hai [S1].")
    pipe, _ = make(llm)
    result = await pipe.run(person("employee"), HINGLISH_Q)
    assert result["status"] == "NO_EVIDENCE" and result["reason"] == "NUMBER_IN_WORDS"
    assert "hazaar" not in result["answer"]


# ---------------------------------------------------------------- cache key with the language
def test_the_cache_key_includes_the_language():
    en = cache_key("roleA", "v4", "What is the hotel limit?", language="en")
    hi = cache_key("roleA", "v4", "What is the hotel limit?", language="hinglish")
    assert en != hi and en == cache_key("roleA", "v4", "what is the hotel limit", language="en")


@pytest.mark.asyncio
async def test_an_english_answer_is_never_served_to_a_hinglish_question_and_back():
    llm = LangLLM()
    cache = MemoryCache()
    pipe, _ = make(llm, cache=cache)
    who = person("employee")
    first = await pipe.run(who, ENGLISH_Q)                 # standalone "What is the hotel limit in Mumbai?"
    second = await pipe.run(who, HINGLISH_Q)               # rewritten to the same English standalone question
    assert first["from_cache"] is False and second["from_cache"] is False
    assert len(llm.systems["answer"]) == 2 and len(cache.data) == 2
    again = await pipe.run(who, HINGLISH_Q)                # same language again: from the cache
    assert again["from_cache"] is True


# ---------------------------------------------------------------- prompts
def test_the_classify_prompt_names_the_finance_topics_and_the_tie_break():
    for topic in ("hotel", "cab", "taxi", "conveyance", "flight", "train", "travel advance", "bill", "invoice",
                  "GST", "cash", "reimbursement", "claims", "salary", "allowance", "meal", "mobile bill", "internet",
                  "approval", "exception", "policy"):
        assert topic in prompts.INTENT_SYSTEM, topic
    assert ('If unsure between "finance_question" and "out_of_scope", choose "finance_question"'
            in " ".join(prompts.INTENT_SYSTEM.split()))
    assert '"language": "en"|"hinglish"' in prompts.INTENT_SYSTEM
    assert "sports, weather, movies, news" in " ".join(prompts.INTENT_SYSTEM.split())


def test_the_answer_prompt_has_the_digits_counts_and_no_totals_rules():
    text = prompts.answer_system("en")
    assert "in digits (for example 2,500 INR)" in text and "Never write a number in words" in text
    assert '"2 nights"' in text and "do raatein" in text
    assert "Do not multiply, add or work out totals" in text
    assert "do not repeat numbers from the question" in text
    assert "{language_rule}" not in text and text.endswith("Write the answer in English.")
    assert prompts.answer_system("hinglish").endswith(prompts.LANGUAGE_RULES["hinglish"])


def test_the_prompt_version_changed():
    assert get_settings().prompt_version == "answer-v6"
