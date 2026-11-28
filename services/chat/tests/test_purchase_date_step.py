"""Bug E: replies to the lead-time warning (confirm_date). Today is fixed at 20 Nov 2026; the laptop's usual delivery
is 5 to 7 days, so 24 Nov is too soon and 28 Nov is fine."""
from datetime import date

import pytest

from app.clients.p2p import P2PRefused
from app.pipeline import hinglish, p2p_agent

from tests.test_purchase_flow import ESTIMATE_TEXT, Chat, FakeP2P, ScriptLLM, make

TODAY = date(2026, 11, 20)
START = "I need 2 laptops by 24 Nov"
WARNING = "Usual delivery takes 5 to 7 days; 2026-11-24 may be too soon. Keep this date or choose a later one?"
DATE_BUTTONS = ["Keep 2026-11-24", "Choose a later date", "Cancel request"]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: TODAY)


async def warned(facts: dict | None = None, p2p: FakeP2P | None = None):
    llm = ScriptLLM({START: {"item": "laptop", "quantity": "2", "need_by": "2026-11-24"}, **(facts or {})},
                    {START: "purchase_request"})
    p2p = p2p or FakeP2P()
    chat = Chat(make(llm, p2p))
    first = await chat.say(START)
    assert first["answer"] == WARNING and chat.step["step"] == "confirm_date"
    assert [a["label"] for a in first["actions"]] == DATE_BUTTONS                  # E1: the buttons are there
    return chat, llm, p2p


def estimates(p2p) -> list[dict]:
    return [kw for name, kw in p2p.calls if name == "estimate"]


# ---------------------------------------------------------------- keep / later / new date
@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["keep", "same date", "ok keep", "theek hai", "chalega", "yahi date", "Keep it"])
async def test_keep_words_keep_the_date_without_a_model_call(reply):
    chat, llm, p2p = await warned()
    calls = llm.extract_calls
    result = await chat.say(reply)
    assert result["answer"].startswith(ESTIMATE_TEXT) and chat.step["step"] == "need_codes"
    assert estimates(p2p)[-1]["need_by"] == "2026-11-24" and llm.extract_calls == calls


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["later", "later one", "aage wali choose krte h date", "baad ki date",
                                   "choose a later date"])
async def test_later_words_ask_for_the_new_date_without_a_model_call(reply):
    chat, llm, p2p = await warned()
    calls = llm.extract_calls
    result = await chat.say(reply)
    assert result["answer"] == "Please tell me the new need-by date."
    assert chat.step["step"] == "need_details" and chat.step["need_by"] is None
    assert llm.extract_calls == calls and estimates(p2p) == []


@pytest.mark.asyncio
async def test_a_date_read_by_code_is_the_new_date():
    chat, llm, p2p = await warned()
    calls = llm.extract_calls
    result = await chat.say("28 tarik tk")
    assert result["answer"].startswith(ESTIMATE_TEXT) and estimates(p2p)[-1]["need_by"] == "2026-11-28"
    assert llm.extract_calls == calls


@pytest.mark.asyncio
async def test_a_date_read_by_the_model_is_checked_again():
    chat, _, p2p = await warned({"2 Dec": {"need_by": "2026-12-02"}, "next Monday": {"need_by": "2026-11-23"}})
    still_soon = await chat.say("next Monday")
    assert still_soon["answer"].startswith("Usual delivery takes 5 to 7 days; 2026-11-23 may be too soon.")
    assert [a["label"] for a in still_soon["actions"]][0] == "Keep 2026-11-23"
    ok = await chat.say("2 Dec")
    assert ok["answer"].startswith(ESTIMATE_TEXT) and estimates(p2p)[-1]["need_by"] == "2026-12-02"


@pytest.mark.asyncio
async def test_the_date_wins_over_keep_words():
    chat, _, p2p = await warned({"theek hai, 2 Dec kar do": {"need_by": "2026-12-02"}})
    await chat.say("theek hai, 2 Dec kar do")
    assert estimates(p2p)[-1]["need_by"] == "2026-12-02"


@pytest.mark.asyncio
async def test_a_negation_is_never_keep():
    chat, _, p2p = await warned()
    result = await chat.say("yahi date nahi chahiye")
    assert estimates(p2p) == [] and chat.step["step"] == "confirm_date"
    assert result["answer"] != WARNING and [a["label"] for a in result["actions"]] == DATE_BUTTONS


@pytest.mark.asyncio
async def test_okh_should_i_share_the_project_code_is_not_keep():
    chat, _, p2p = await warned()
    result = await chat.say("okh, should i share the project code")
    assert estimates(p2p) == [] and chat.step["step"] == "confirm_date" and result["answer"] != WARNING


# ---------------------------------------------------------------- other content during confirm_date
@pytest.mark.asyncio
async def test_codes_given_during_confirm_date_are_still_checked():
    p2p = FakeP2P()
    p2p.code_answers = [P2PRefused(422, "wrong_code", "Task code T99 does not exist under project PRJ-101.",
                                   {"which": "task", "reason": "not_found"})]
    chat, _, p2p = await warned({"PRJ-101 T99": {"project_code": "PRJ-101", "task_code": "T99"}}, p2p)
    noted = await chat.say("PRJ-101 T99")
    assert noted["answer"].startswith("Noted PRJ-101 / T99; I will check the codes right after the date is settled.")
    assert "2026-11-24 may be too soon" in noted["answer"] and noted["answer"] != WARNING
    assert [a["label"] for a in noted["actions"]] == DATE_BUTTONS
    result = await chat.say("keep")
    # P2.4 fix A: codes already given -> P2P's "Please give the project code..." line is not repeated
    assert result["answer"].startswith(ESTIMATE_TEXT.split(" Please give")[0]) and "Task code T99" in result["answer"]
    assert "Please give the project code and task code" not in result["answer"]
    assert [name for name, _ in p2p.calls][-2:] == ["estimate", "codes"]       # estimate first, then the codes
    assert chat.step["step"] == "need_codes"


@pytest.mark.asyncio
async def test_an_address_during_confirm_date_is_changed_and_the_date_asked_once():
    msg = "deliver to 193 RPS Colony, South Delhi"
    chat, _, _ = await warned({msg: {"intent": "change_address", "delivery_location": "193 RPS Colony, South Delhi"}})
    result = await chat.say(msg)
    assert result["answer"].startswith("Delivery address updated to 193 RPS Colony, South Delhi. 2026-11-24 may be")
    assert result["answer"].count("may be too soon") == 1 and chat.step["step"] == "confirm_date"
    assert [a["label"] for a in result["actions"]] == DATE_BUTTONS


@pytest.mark.asyncio
async def test_no_loop_unclear_replies_never_repeat_the_same_text():
    chat, _, _ = await warned()
    answers = [(await chat.say(text))["answer"] for text in ("hmm", "accha", "ji")]
    assert WARNING not in answers
    assert answers[0] != answers[1] and answers[1] != answers[2]
    assert answers[1] == p2p_agent.DATE_PLAIN
    assert chat.step["step"] == "confirm_date" and [a["label"] for a in chat.step["actions"]] == DATE_BUTTONS


@pytest.mark.asyncio
async def test_an_unrelated_question_still_ends_the_dialog():
    question = "What is the hotel limit in Mumbai?"
    chat, _, _ = await warned({question: {"intent": "other"}})
    result = await chat.say(question)
    assert "[S1]" in result["answer"] and chat.step is None


# ---------------------------------------------------------------- the word rules
@pytest.mark.parametrize("text,expected", [
    ("keep", "keep"), ("same date", "keep"), ("theek hai", "keep"), ("thik hai", "keep"), ("chalega", "keep"),
    ("yahi date", "keep"), ("ok keep", "keep"),
    ("later", "later"), ("later one", "later"), ("aage wali", "later"), ("aage ki date", "later"),
    ("baad ki date", "later"), ("baad wali", "later"), ("yahi date nahi, baad ki date", "later"),
    ("ok", None), ("okh, should i share the project code", None), ("yahi date nahi chahiye", None),
    ("don't keep", None), ("mat rakho yahi date", None), ("theek hai, 2 Dec kar do", None),
    ("keep it till dec", None),
])
def test_date_choice(text, expected):
    assert hinglish.date_choice(text) == expected
