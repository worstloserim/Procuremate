"""Manual test round 2: F (changing the date after it was settled), G (a status question inside an open purchase
dialog) and E2b ("30 tk", ordinals). Today is fixed at 20 Nov 2026; the laptop's usual delivery is 5 to 7 days."""
from datetime import date, timedelta

import pytest

from app.pipeline import hinglish, p2p_agent

from tests.test_p2p_questions import QuestionsP2P
from tests.test_purchase_flow import APPROVER_TEXT, ESTIMATE_TEXT, Chat, ScriptLLM, make

TODAY = date(2026, 11, 20)
START = "I need 2 laptops by 30 Nov"
CODES = {"project_code": "PRJ-101", "task_code": "T01"}
DATE_BUTTONS = ["Keep 2026-11-22", "Choose a later date", "Cancel request"]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: TODAY)


async def at_step(step: str, facts: dict | None = None, tickets=None):
    llm = ScriptLLM({START: {"item": "laptop", "quantity": "2", "need_by": "2026-11-30"}, "PRJ-101 T01": CODES,
                     **(facts or {})}, {START: "purchase_request"})
    p2p = QuestionsP2P(tickets=tickets)
    chat = Chat(make(llm, p2p))
    await chat.say(START)
    if step == "need_confirm":
        await chat.say("PRJ-101 T01")
    assert chat.step["step"] == step
    return chat, llm, p2p


def estimates(p2p) -> list[dict]:
    return [kw for name, kw in p2p.calls if name == "estimate"]


# ---------------------------------------------------------------- F) the date changes after it was settled
@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["mujhe later date pr chahiye", "I want a later date"])
async def test_later_date_at_need_codes_asks_for_the_new_date_then_estimates_again(reply):
    chat, _, p2p = await at_step("need_codes")
    first_id = estimates(p2p)[0]["request_id"]
    asked = await chat.say(reply)
    assert asked["answer"] == "Please tell me the new need-by date."
    assert chat.step["step"] == "need_details" and chat.step["need_by"] is None
    assert chat.step["requisition_id"] is None
    again = await chat.say("2 Dec")                        # read by code (day + month)
    assert again["answer"].startswith(ESTIMATE_TEXT) and chat.step["step"] == "need_codes"
    new = estimates(p2p)[-1]
    assert new["need_by"] == "2026-12-02" and new["request_id"] != first_id   # a new requisition in P2P
    assert (new["item_code"], new["quantity"]) == ("IT001", "2")


@pytest.mark.asyncio
async def test_later_date_at_need_confirm_keeps_the_codes_and_checks_them_again():
    chat, _, p2p = await at_step("need_confirm")
    asked = await chat.say("I want a later date")
    assert asked["answer"] == "Please tell me the new need-by date."
    assert chat.step["pending_codes"] == CODES
    result = await chat.say("2 Dec")
    assert result["answer"].startswith(ESTIMATE_TEXT.split(" Please give")[0])   # P2.4 fix A: not asked again
    assert result["answer"].endswith(APPROVER_TEXT) and "Please give the project code" not in result["answer"]
    assert [name for name, _ in p2p.calls][-2:] == ["estimate", "codes"]
    assert p2p.calls[-1][1] == CODES and chat.step["step"] == "need_confirm"


@pytest.mark.asyncio
async def test_a_new_hinglish_date_at_need_confirm_is_used_directly():
    chat, _, p2p = await at_step("need_confirm")
    result = await chat.say("28 tarik tk chahiye")
    assert estimates(p2p)[-1]["need_by"] == "2026-11-28"
    assert result["answer"].startswith(ESTIMATE_TEXT.split(" Please give")[0]) and APPROVER_TEXT in result["answer"]
    assert chat.step["step"] == "need_confirm"


@pytest.mark.asyncio
async def test_a_new_date_read_by_the_model_at_need_confirm():
    chat, _, p2p = await at_step("need_confirm", {"make it next month, the 7th": {"need_by": "2026-12-07"}})
    await chat.say("make it next month, the 7th")
    assert estimates(p2p)[-1]["need_by"] == "2026-12-07" and chat.step["step"] == "need_confirm"


@pytest.mark.asyncio
async def test_a_too_soon_new_date_gives_the_lead_time_warning():
    chat, _, p2p = await at_step("need_codes")
    result = await chat.say("deliver by 22nd")
    assert result["answer"] == ("Usual delivery takes 5 to 7 days; 2026-11-22 may be too soon. "
                                "Keep this date or choose a later one?")
    assert [a["label"] for a in result["actions"]] == DATE_BUTTONS and len(estimates(p2p)) == 1


@pytest.mark.asyncio
async def test_codes_later_does_not_reopen_the_date():
    chat, _, p2p = await at_step("need_codes")
    result = await chat.say("I'll share the codes later")
    # owner decision 2 Dec (waiting for the partner): the draft is kept, the code question is not repeated
    assert result["answer"].startswith("Okay, I have kept your request: ")
    assert result["answer"].endswith("Send me the project code and task code here any time.")
    assert chat.step["step"] == "need_codes" and len(estimates(p2p)) == 1


@pytest.mark.asyncio
async def test_kal_tak_codes_bhejta_hu_is_not_a_new_date_at_need_codes():
    chat, _, p2p = await at_step("need_codes")
    await chat.say("kal tak codes bhejta hu")
    assert chat.step["step"] == "need_codes" and len(estimates(p2p)) == 1


# ---------------------------------------------------------------- G) status question inside the dialog
STATUS_EN = "What is the status of my request?"
STATUS_HI = "mene phele ek request di hui h uska kya status h"


def status_lines(answer: str) -> bool:
    return answer.startswith("Your purchase requests:") and "RT0000001: 2 each Laptop Dell 5440" in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [STATUS_EN, STATUS_HI])
async def test_status_at_need_details_keeps_the_dialog(question):
    msg = "I need a laptop"
    llm = ScriptLLM({msg: {"item": "laptop"}}, {msg: "purchase_request"})
    p2p = QuestionsP2P()
    chat = Chat(make(llm, p2p))
    await chat.say(msg)
    before, calls = dict(chat.step), llm.extract_calls
    result = await chat.say(question)
    assert status_lines(result["answer"])
    assert result["answer"].endswith("Back to your new request: Please tell me the quantity and the need-by date.")
    assert chat.step["step"] == "need_details" and chat.step["item_code"] == before["item_code"]
    assert [a["label"] for a in result["actions"]] == ["Cancel request"]
    assert llm.extract_calls == calls                     # read by code, no model call


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [STATUS_EN, STATUS_HI, "kya hua mere request ka"])
async def test_status_at_need_codes_keeps_the_dialog(question):
    chat, _, _ = await at_step("need_codes")
    result = await chat.say(question)
    assert status_lines(result["answer"])
    assert result["answer"].endswith("Back to your new request: Please give the project code and task code.")
    assert chat.step["step"] == "need_codes" and chat.step["requisition_id"] == "req-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [STATUS_EN, STATUS_HI])
async def test_status_at_confirm_date_keeps_the_dialog_and_the_buttons(question):
    msg = "I need 2 laptops by 22 Nov"
    llm = ScriptLLM({msg: {"item": "laptop", "quantity": "2", "need_by": "2026-11-22"}}, {msg: "purchase_request"})
    chat = Chat(make(llm, QuestionsP2P()))
    await chat.say(msg)
    assert chat.step["step"] == "confirm_date"
    result = await chat.say(question)
    assert status_lines(result["answer"])
    assert result["answer"].endswith("Back to your new request: 2026-11-22 may be too soon (usual delivery 5 to 7 "
                                     "days). Keep it, or type a later date?")
    assert chat.step["step"] == "confirm_date" and [a["label"] for a in result["actions"]] == DATE_BUTTONS


@pytest.mark.asyncio
async def test_status_read_by_the_model_also_keeps_the_dialog():
    question = "has my earlier laptop order been approved by the partner?"
    chat, _, _ = await at_step("need_codes", {question: {"intent": "status"}})
    result = await chat.say(question)
    assert status_lines(result["answer"]) and chat.step["step"] == "need_codes"


@pytest.mark.asyncio
async def test_status_with_no_raised_tickets_says_this_one_is_not_raised_yet():
    chat, _, _ = await at_step("need_codes", tickets=[])
    result = await chat.say(STATUS_EN)
    assert result["answer"].startswith("You have no raised purchase requests yet; the one we are working on is not "
                                       "raised yet.")
    assert chat.step["step"] == "need_codes"


def test_status_words():
    for text in (STATUS_EN, STATUS_HI, "kya hua mere request ka", "any update on my order?", "where is RT0000296",
                 "kahan tak pahuncha mera order"):
        assert hinglish.asks_status(text), text
    for text in ("kya mera order aa jayga", "mujhe 2 laptop chahiye", "PRJ-101 T01"):
        assert not hinglish.asks_status(text), text


# ---------------------------------------------------------------- E2b) "30 tk" and ordinals
@pytest.mark.parametrize("text,expected", [
    ("30 tk", date(2026, 11, 30)), ("30 tak chahiye", date(2026, 11, 30)), ("30th tak", date(2026, 11, 30)),
    ("24 tarik tk", date(2026, 11, 24)), ("15 tk", date(2026, 12, 15)),          # the 15th has passed: next month
    ("by 30th", date(2026, 11, 30)), ("till the 28th", date(2026, 11, 28)), ("before 5th", date(2026, 12, 5)),
    ("30th Nov", date(2026, 11, 30)), ("2 Dec", date(2026, 12, 2)), ("Dec 2nd", date(2026, 12, 2)),
    ("10 Nov", date(2027, 11, 10)),                                              # passed this year: next year
    ("deliver to 5th floor, 193 rps colony", None), ("4th cross", None), ("2nd main road", None),
    ("30th", None), ("2 laptop chahiye", None),
])
def test_explicit_dates(text, expected):
    assert hinglish.need_by_date(text, TODAY) == expected


def test_relative_words_only_when_allowed():
    assert hinglish.need_by_date("kal tak codes bhejta hu", TODAY) == TODAY + timedelta(days=1)
    assert hinglish.need_by_date("kal tak codes bhejta hu", TODAY, relative=False) is None
    assert hinglish.need_by_date("30 tk", TODAY, relative=False) == date(2026, 11, 30)


@pytest.mark.asyncio
async def test_an_address_with_an_ordinal_is_not_a_date():
    msg = "deliver to 5th floor, 193 rps colony"
    chat, _, p2p = await at_step("need_codes", {msg: {"intent": "change_address",
                                                      "delivery_location": "5th floor, 193 rps colony"}})
    result = await chat.say(msg)
    assert result["answer"].startswith("Delivery address updated to 5th floor, 193 rps colony.")
    assert len(estimates(p2p)) == 1 and chat.step["need_by"] == "2026-11-30"
