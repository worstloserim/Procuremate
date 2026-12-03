"""P1.5 manual-test fixes D1-D5: intent on the original message, mixed Hinglish messages, the lead-time warning,
Hinglish dates, and fewer model calls per purchase turn. Today is fixed at 20 Nov 2026."""
from datetime import date

import pytest

from app.llm.provider import LLMResult
from app.pipeline import hinglish, p2p_agent
from app.pipeline.p2p_extract import build_messages
from app.pipeline.prompts import INTENT_SYSTEM

from tests.test_purchase_flow import ESTIMATE_TEXT, Chat, FakeP2P, ScriptLLM, make

TODAY = date(2026, 11, 20)          # LAPTOP lead time 5-7 days -> earliest usual date 25 Nov
MSG1 = "mujhe 2 laptop delhi m 193 rps colony south delhi 110062 address m chahiye"
MSG2 = "24 tarik tk chahiye .kya mera order aa jayga"
MSG3 = "btaya toh 2 laptop chahiye mujhe 28 tarik tk address upr diya h"
ADDRESS = "193 RPS Colony, South Delhi 110062"
# Owner decision 2 Dec (language fallback): these Hinglish dialogs are answered in Hinglish (P2P texts stay English)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: TODAY)


# ---------------------------------------------------------------- Hinglish rules (D4)
def test_hinglish_dates():
    assert hinglish.need_by_date("24 tarik tk chahiye", TODAY) == date(2026, 11, 24)
    assert hinglish.need_by_date("28 tarik tak", TODAY) == date(2026, 11, 28)
    assert hinglish.need_by_date("24 tarik tk", date(2026, 11, 26)) == date(2026, 12, 24)   # passed -> next month
    assert hinglish.need_by_date("31 tarikh tak", TODAY) == date(2026, 12, 31)              # no 31 Nov
    assert hinglish.need_by_date("kal chahiye", TODAY) == date(2026, 11, 21)
    assert hinglish.need_by_date("parso tak", TODAY) == date(2026, 11, 22)
    assert hinglish.need_by_date("agle hafte chahiye", TODAY) == date(2026, 11, 27)
    assert hinglish.need_by_date("do laptop chahiye", TODAY) is None


def test_hinglish_delivery_questions():
    for text in ("kya mera order aa jayga", "kab tak aayega?", "how long will it take", "kitne din lagenge"):
        assert hinglish.asks_delivery_time(text), text
    assert not hinglish.asks_delivery_time("mujhe 2 laptop chahiye")


def test_extraction_prompt_teaches_hinglish():
    system = build_messages(MSG2, "need_details", None, TODAY)[0]["content"]
    for word in ('"24 tarik tak"', '"kal" = tomorrow', '"agle hafte"', '"do laptop" = 2', "never \"other\""):
        assert word in system, word


# ---------------------------------------------------------------- the three manual-test messages (D2, D3, D4)
def script(msg2_facts=None) -> ScriptLLM:
    return ScriptLLM({
        MSG1: {"intent": "continue", "item": "laptop", "quantity": "2", "delivery_location": ADDRESS},
        MSG2: msg2_facts or {"intent": "other"},        # the model's bad reading from the manual test
        MSG3: {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": "2026-11-28"},
    }, {MSG1: "purchase_request"})


@pytest.mark.asyncio
async def test_first_message_fills_item_quantity_address_and_asks_only_the_date():
    chat = Chat(make(script(), FakeP2P()))
    result = await chat.say(MSG1)
    assert result["answer"] == "Please need-by date bataiye."
    step = chat.step
    assert (step["item_code"], step["quantity"], step["delivery_location"]) == ("IT001", "2", ADDRESS)
    assert step["step"] == "need_details"


@pytest.mark.asyncio
async def test_mixed_message_fills_the_date_keeps_the_dialog_and_warns_about_lead_time():
    p2p = FakeP2P()
    chat = Chat(make(script(), p2p))
    await chat.say(MSG1)
    result = await chat.say(MSG2)
    # P1.6: MSG2 also asks "kya mera order aa jayga", so a direct verdict comes first, then the question
    assert result["answer"] == ("24 Nov (next Tuesday) bahut jaldi hai: usual delivery 5 se 7 din mein hoti hai. "
                                "Yahi date rakhein ya baad ki date chunein?")
    assert chat.step["step"] == "confirm_date" and chat.step["need_by"] == "2026-11-24"
    assert [a["label"] for a in result["actions"]] == ["2026-11-24 rakhein", "Baad ki date chunein", "Request cancel karein"]
    assert "estimate" not in [c[0] for c in p2p.calls]


@pytest.mark.asyncio
async def test_new_date_with_address_from_above_goes_on_to_the_estimate():
    p2p = FakeP2P()
    llm = script()
    chat = Chat(make(llm, p2p))
    await chat.say(MSG1)
    await chat.say(MSG2)
    result = await chat.say(MSG3)
    assert result["answer"].startswith(ESTIMATE_TEXT) and chat.step["step"] == "need_codes"
    estimate = p2p.calls[-1][1]
    assert (estimate["need_by"], estimate["delivery_location"], estimate["quantity"]) == ("2026-11-28", ADDRESS, "2")
    assert f"delivery address={ADDRESS}" in llm.extract_prompts[-1]          # the context the model saw
    assert f"user: {MSG1}" in llm.extract_prompts[-1]


@pytest.mark.asyncio
async def test_keep_date_button_goes_on_without_a_model_call():
    p2p, llm = FakeP2P(), script()
    chat = Chat(make(llm, p2p))
    await chat.say(MSG1)
    warned = await chat.say(MSG2)
    calls = llm.extract_calls
    await chat.say(warned["actions"][0]["reply"])                         # "Keep the date 2026-11-24"
    assert llm.extract_calls == calls and chat.step["step"] == "need_codes"
    assert p2p.calls[-1][1]["need_by"] == "2026-11-24"                     # a warning only: the date was kept


@pytest.mark.asyncio
async def test_choose_a_later_date_asks_for_it():
    chat = Chat(make(script(), FakeP2P()))
    await chat.say(MSG1)
    warned = await chat.say(MSG2)
    result = await chat.say(warned["actions"][1]["reply"])
    assert result["answer"] == "Please nayi need-by date bataiye."
    assert chat.step["step"] == "need_details" and chat.step["need_by"] is None


@pytest.mark.asyncio
async def test_delivery_time_side_question_is_answered_and_the_step_kept():
    llm = ScriptLLM({MSG1 + " by 2099-12-15": {"item": "laptop", "quantity": "2", "need_by": "2099-12-15"},
                     "kab tak aayega?": {"intent": "other"}}, {MSG1 + " by 2099-12-15": "purchase_request"})
    chat = Chat(make(llm, FakeP2P()))
    await chat.say(MSG1 + " by 2099-12-15")
    assert chat.step["step"] == "need_codes"
    result = await chat.say("kab tak aayega?")
    assert result["answer"] == ("Order ke baad usual delivery mein 5 se 7 din lagte hain. "
                                "Please project code aur task code dijiye.")
    assert chat.step["step"] == "need_codes"


# ---------------------------------------------------------------- intent on the original message (D1)
class RewritingLLM(ScriptLLM):
    """A model whose rewrite turns the purchase into a process question (the manual-test failure)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.rewrites, self.classified = 0, []

    async def complete(self, messages, **kw):
        system = messages[0]["content"]
        if system.startswith("You rewrite"):
            self.rewrites += 1
            return LLMResult("What is the process for creating a purchase request?", "fake:light", 1, 1, 1)
        if system.startswith("You classify"):
            self.classified.append((messages[-1]["content"], system))
        return await super().complete(messages, **kw)


@pytest.mark.asyncio
async def test_intent_is_read_from_the_original_message_with_history_as_context():
    msg = "I need 2 laptops by next Friday"
    llm = RewritingLLM({msg: {"item": "laptop", "quantity": "2", "need_by": "2099-12-15"}},
                       {msg: "purchase_request"})
    chat = Chat(make(llm, FakeP2P()))
    chat.history = [{"role": "user", "content": "What is the hotel limit?"},
                    {"role": "assistant", "content": "Rs 5,000 per night [S1]."}]
    result = await chat.say(msg)
    assert result["status"] == "ANSWERED" and chat.step["step"] == "need_codes"
    original, system = llm.classified[0]
    assert original == msg and "user: What is the hotel limit?" in system     # history only as context
    assert llm.rewrites == 0                                                 # no rewrite on the purchase path


def test_intent_prompt_has_the_purchase_and_status_rules():
    assert '"i want laptop"' in INTENT_SYSTEM and "chahiye" in INTENT_SYSTEM
    assert "never ticket_status" in INTENT_SYSTEM


# ---------------------------------------------------------------- model calls per purchase turn (D5)
@pytest.mark.asyncio
async def test_a_new_purchase_is_two_model_calls_and_buttons_are_none():
    msg = "I need 2 laptops by 15 Dec 2099"
    llm = RewritingLLM({msg: {"item": "laptop", "quantity": "2", "need_by": "2099-12-15"},
                        "PRJ-101 T01": {"project_code": "PRJ-101", "task_code": "T01"}}, {msg: "purchase_request"})
    chat = Chat(make(llm, FakeP2P()))
    chat.history = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "Hello!"}]
    await chat.say(msg)
    assert (len(llm.classified), llm.rewrites, llm.extract_calls) == (1, 0, 1)   # classify + purchase only
    await chat.say("PRJ-101 T01")
    assert llm.extract_calls == 2 and len(llm.classified) == 1                    # open step: one call
    confirm = await chat.say("Yes, send the approval request")                    # the button's reply
    assert llm.extract_calls == 2 and "RT0000001" in confirm["answer"]            # no model call
