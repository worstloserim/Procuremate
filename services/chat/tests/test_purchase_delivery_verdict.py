"""P1.6 addition: "will it arrive by X?" gets a direct verdict against the lead time of the chosen item's vendors,
in English and Hinglish, with no extra model call. Today is fixed at Wed 25 Nov 2026; the laptop's usual delivery
is 5 to 7 days, so (owner decision 25 Nov, three levels):
  before 30 Nov          too soon (warning + buttons), e.g. 27 Nov (this Friday)
  30 Nov and 1 Dec       might be tight (the flow goes on)
  2 Dec and later        should work"""
from datetime import date

import pytest

from app.pipeline import hinglish, p2p_agent
from app.pipeline.p2p_extract import build_messages

from tests.test_purchase_flow import ESTIMATE_TEXT, Chat, FakeP2P, ScriptLLM, make

TODAY = date(2026, 11, 25)   # a Wednesday
NEED = "mujhe 2 laptop chahiye"
FACTS_NEED = {"intent": "continue", "item": "laptop", "quantity": "2"}
KEEP_OR_LATER = "Keep this date or choose a later one?"
# Owner decision 2 Dec (language fallback): a dialog that starts in Hinglish ("mujhe 2 laptop chahiye") answers in
# Hinglish; P2P's own estimate text stays English. English openers below keep the English verdicts.
HI_KEEP_OR_LATER = "Yahi date rakhein ya baad ki date chunein?"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: TODAY)


async def chat_with_item(facts: dict) -> tuple[Chat, ScriptLLM, FakeP2P]:
    """The item and quantity are known; the bot asked for the need-by date."""
    llm, p2p = ScriptLLM({NEED: FACTS_NEED, **facts}, {NEED: "purchase_request"}), FakeP2P()
    chat = Chat(make(llm, p2p))
    await chat.say(NEED)
    assert chat.step["step"] == "need_details" and chat.step["item_code"] == "IT001"
    return chat, llm, p2p


# ---------------------------------------------------------------- rules
@pytest.mark.parametrize("text", [
    "kya mujhe vo iss friday tak mil skte h", "30 tk mil jyga?", "can I get it by 5 Dec?",
    "Can I get 2 laptops by 5 Dec?", "will it arrive by Friday?", "would they reach before 30th", "mil jaega kya",
    "kya 30 tak aa jayga", "mil sakta hai 2 dec tak?"])
def test_delivery_questions(text):
    assert hinglish.asks_delivery_time(text), text


@pytest.mark.parametrize("text", ["deliver by 22nd", "mujhe 2 laptop chahiye", "I need it by 5 Dec",
                                  "PRJ-101 T01"])
def test_not_delivery_questions(text):
    assert not hinglish.asks_delivery_time(text), text


@pytest.mark.parametrize("text, expected", [
    ("iss friday tak", date(2026, 11, 27)), ("this Friday", date(2026, 11, 27)), ("by friday", date(2026, 11, 27)),
    ("friday tak chahiye", date(2026, 11, 27)), ("shukravar tak", date(2026, 11, 27)),
    ("wednesday ko", date(2026, 11, 25)),                      # today counts
    ("next friday", date(2026, 12, 4)), ("agle monday", date(2026, 11, 30)),
    ("sat tak", None), ("sun ko bolo", None)])                 # "sat" = seven, "sun" = listen: never a weekday
def test_weekday_dates(text, expected):
    assert hinglish.need_by_date(text, TODAY) == expected
    assert hinglish.need_by_date(text, TODAY, relative=False) is None   # weekdays are relative dates


def test_next_weekday_said_on_a_friday_is_the_coming_one():
    assert hinglish.need_by_date("next Monday", date(2026, 11, 20)) == date(2026, 11, 23)


# ---------------------------------------------------------------- the model and the code agree (owner decision 25 Nov)
def test_the_extraction_prompt_has_the_same_weekday_dates():
    system = build_messages("agle friday tak chahiye", "need_details", None, TODAY)[0]["content"]
    assert "next calendar week" in system and "today counts" in system
    assert "Friday 2026-11-27" in system                       # this/iss Friday
    assert "Friday 2026-12-04" in system                       # next/agle Friday
    assert hinglish.week_calendar(TODAY) in system


@pytest.mark.asyncio
@pytest.mark.parametrize("msg, model_date, expected", [
    ("agle friday tak chahiye", "2026-12-04", "2026-12-04"),   # the model follows the prompt
    ("agle friday tak chahiye", "2026-11-27", "2026-12-04"),   # the model reads "next" as the coming one: rule wins
    ("agle friday tak chahiye", None, "2026-12-04"),           # the model reads nothing: code path
    ("iss friday tak chahiye", "2026-11-27", "2026-11-27"),
    ("iss friday tak chahiye", None, "2026-11-27"),
    ("I need it by next Friday", "2026-11-27", "2026-12-04"),
])
async def test_model_path_and_code_path_give_the_same_date(msg, model_date, expected):
    chat, _, _ = await chat_with_item({msg: {"intent": "continue", "need_by": model_date}})
    await chat.say(msg)
    assert chat.step["need_by"] == expected


@pytest.mark.parametrize("day, expected", [
    (date(2026, 11, 25), "25 Nov (today)"), (date(2026, 11, 26), "26 Nov (tomorrow)"),
    (date(2026, 11, 27), "27 Nov (this Friday)"), (date(2026, 11, 30), "30 Nov (next Monday)"),
    (date(2026, 12, 5), "5 Dec"), (date(2027, 1, 4), "4 Jan 2027")])
def test_readable_date(day, expected):
    assert hinglish.readable_date(day, TODAY) == expected


# ---------------------------------------------------------------- verdicts in the chat
@pytest.mark.asyncio
async def test_hinglish_this_friday_is_too_soon_then_the_date_question_and_buttons():
    msg = "kya mujhe vo iss friday tak mil skte h"
    chat, llm, p2p = await chat_with_item({msg: {"intent": "other"}})     # the model reads nothing: code does
    result = await chat.say(msg)
    assert result["answer"] == f"27 Nov (this Friday) bahut jaldi hai: usual delivery 5 se 7 din mein hoti hai. {HI_KEEP_OR_LATER}"
    assert chat.step["step"] == "confirm_date" and chat.step["need_by"] == "2026-11-27"
    assert [a["label"] for a in result["actions"]] == ["2026-11-27 rakhein", "Baad ki date chunein", "Request cancel karein"]
    assert [a["reply"] for a in result["actions"]][0] == "Keep the date 2026-11-27"   # the reply stays English
    assert "estimate" not in [c[0] for c in p2p.calls]


@pytest.mark.asyncio
async def test_hinglish_30_tk_might_be_tight_then_the_estimate_without_buttons():
    msg = "30 tk mil jyga?"
    chat, llm, p2p = await chat_with_item({msg: {"intent": "other"}})
    calls = llm.extract_calls
    result = await chat.say(msg)
    assert result["answer"].startswith("30 Nov (next Monday) thoda tight ho sakta hai: usual delivery 5 se 7 din mein "
                                       "hoti hai. " + ESTIMATE_TEXT)
    assert chat.step["step"] == "need_codes" and p2p.calls[-1][1]["need_by"] == "2026-11-30"
    assert [a["label"] for a in result["actions"]] == ["Request cancel karein"]   # no Keep / Later buttons
    assert llm.extract_calls == calls + 1                                  # the usual one call, nothing extra


@pytest.mark.parametrize("day, level", [
    (date(2026, 11, 29), "too_soon"), (date(2026, 11, 30), "tight"), (date(2026, 12, 1), "tight"),
    (date(2026, 12, 2), "ok"), (date(2026, 12, 20), "ok")])
def test_three_levels_at_the_edges(day, level):
    assert p2p_agent.RequestAgent._lead_level(day, {"min": 5, "max": 7}, TODAY) == level


def test_one_lead_time_has_no_tight_band():
    lead = {"min": 5, "max": 5}
    assert p2p_agent.RequestAgent._lead_level(date(2026, 11, 29), lead, TODAY) == "too_soon"
    assert p2p_agent.RequestAgent._lead_level(date(2026, 11, 30), lead, TODAY) == "ok"
    assert p2p_agent.RequestAgent._lead_level(date(2026, 11, 30), None, TODAY) is None


@pytest.mark.asyncio
async def test_2_dec_should_work():
    msg = "2 dec tak mil jayega?"
    chat, _, _ = await chat_with_item({msg: {"intent": "other"}})
    result = await chat.say(msg)
    assert result["answer"].startswith("2 Dec chal jayega: usual delivery 5 se 7 din mein hoti hai. " + ESTIMATE_TEXT)


@pytest.mark.asyncio
async def test_english_first_message_with_a_date_question():
    msg = "Can I get 2 laptops by 5 Dec?"
    llm = ScriptLLM({msg: {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": "2026-12-05"}},
                    {msg: "purchase_request"})
    chat = Chat(make(llm, FakeP2P()))
    result = await chat.say(msg)
    assert result["answer"].startswith("5 Dec should work: usual delivery is 5 to 7 days. " + ESTIMATE_TEXT)


@pytest.mark.asyncio
async def test_item_not_known_yet():
    msg = "can I get it by 5 Dec?"
    llm = ScriptLLM({msg: {"intent": "continue", "need_by": "2026-12-05"}}, {msg: "purchase_request"})
    chat = Chat(make(llm, FakeP2P()))
    result = await chat.say(msg)
    assert result["answer"].startswith("The delivery time is known once the item is clear. Please tell me the item")
    assert chat.step["need_by"] == "2026-12-05"


@pytest.mark.asyncio
async def test_question_at_the_lead_time_warning_with_a_later_date():
    first, again = "iss friday tak chahiye", "30 tk mil jyga?"
    chat, llm, p2p = await chat_with_item({first: {"intent": "continue", "need_by": "2026-11-27"}})
    warned = await chat.say(first)
    assert warned["answer"].startswith("Usual delivery mein 5 se 7 din lagte hain; 2026-11-27 shayad bahut jaldi hai.")  # no question
    calls = llm.extract_calls
    result = await chat.say(again)                                          # read by code, no model call
    assert result["answer"].startswith("30 Nov (next Monday) thoda tight ho sakta hai: usual delivery 5 se 7 din "
                                       "mein hoti hai. " + ESTIMATE_TEXT)
    assert llm.extract_calls == calls and p2p.calls[-1][1]["need_by"] == "2026-11-30"


@pytest.mark.asyncio
async def test_same_date_question_after_the_estimate_keeps_the_step():
    start, ask = "I need 2 laptops by 5 Dec", "can I get it by 5 Dec?"
    llm = ScriptLLM({start: {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": "2026-12-05"},
                     ask: {"intent": "other", "need_by": "2026-12-05", "asks_delivery_time": True}},
                    {start: "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p))
    await chat.say(start)
    assert chat.step["step"] == "need_codes"
    result = await chat.say(ask)
    assert result["answer"] == ("5 Dec should work: usual delivery is 5 to 7 days. "
                                "Please give the project code and task code.")
    assert chat.step["step"] == "need_codes" and len([c for c in p2p.calls if c[0] == "estimate"]) == 1


@pytest.mark.asyncio
async def test_no_lead_time_on_record():
    msg = "30 tk mil jyga?"
    no_lead = {"item_code": "IT009", "name": "Chair", "unit": "each", "lead_time_days": None}
    llm = ScriptLLM({NEED.replace("laptop", "chair"): {**FACTS_NEED, "item": "chair"}, msg: {"intent": "other"}},
                    {NEED.replace("laptop", "chair"): "purchase_request"})
    chat = Chat(make(llm, FakeP2P(items=[no_lead])))
    await chat.say(NEED.replace("laptop", "chair"))
    result = await chat.say(msg)
    assert result["answer"].startswith("Is item ka usual delivery time abhi record mein nahi hai, isliye main nahi "
                                       "bata sakta ki 30 Nov (next Monday) chalega ya nahi.")
