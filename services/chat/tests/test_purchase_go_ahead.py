"""P2.4 chat fixes (owner, 28 Nov):
A. The first message already has the project and task: they are not asked again; P2P checks them right after the
   estimate and the reply ends with "...is valid... Shall I send the approval request?".
B. The same message also gives the go-ahead ("...then send for approval", "bhej do", "send it", typos like
   "end for approval"): with valid codes the ticket is raised at once and the reply says so. Invalid codes or a
   budget hold: nothing is sent and the reply says why. Unclear words ("maybe", "dekhte hain") still ask.
   A typo of "send" counts only next to an approval word: "end this chat" never raises a ticket."""
import pytest

from app.clients.p2p import P2PRefused
from app.pipeline import hinglish

from tests.test_purchase_flow import (APPROVER_TEXT, ESTIMATE_TEXT, FUTURE, Chat, FakeP2P, ScriptLLM, make)

BASE = "I need 2 laptops by 15 Dec 2099 for project PRJ-101 task T01"
FACTS = {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": FUTURE, "project_code": "PRJ-101",
         "task_code": "T01"}
ASK = "Please give the project code and task code"


def chat_for(message: str, p2p: FakeP2P | None = None, facts: dict | None = None):
    llm = ScriptLLM({message: facts or FACTS}, {message: "purchase_request"})
    p2p = p2p or FakeP2P()
    return Chat(make(llm, p2p)), p2p


def names(p2p) -> list[str]:
    return [c[0] for c in p2p.calls]


# ---------------------------------------------------------------- A
@pytest.mark.asyncio
async def test_codes_in_the_first_message_are_checked_not_asked_again():
    chat, p2p = chat_for(BASE)
    result = await chat.say(BASE)
    assert names(p2p) == ["search", "estimate", "codes"]
    assert p2p.calls[2][1] == {"project_code": "PRJ-101", "task_code": "T01"}
    assert result["answer"].startswith(ESTIMATE_TEXT.split(" Please give")[0])
    assert ASK not in result["answer"]                                     # never asked again
    assert result["answer"].endswith(APPROVER_TEXT)                        # "...is valid... Shall I send...?"
    assert chat.step["step"] == "need_confirm" and "pending_codes" not in chat.step
    assert result["actions"][0]["label"] == "Yes, send for approval"


@pytest.mark.asyncio
async def test_a_wrong_code_in_the_first_message_says_which_one():
    p2p = FakeP2P()
    p2p.code_answers = [P2PRefused(422, "wrong_code", "Task code T99 does not exist under project PRJ-101.",
                                   {"which": "task"})]
    chat, _ = chat_for(BASE, p2p)
    result = await chat.say(BASE)
    assert "Task code T99 does not exist" in result["answer"] and chat.step["step"] == "need_codes"
    assert "confirm" not in names(p2p)


# ---------------------------------------------------------------- B
GO_MESSAGES = [
    BASE + ", if the project code is correct then send for approval",
    BASE + " bhej do",
    BASE + ", send it",
    BASE + ", end for approval",                     # typo of send, next to an approval word
    BASE + ", please send it for aproval",           # typo of approval
    BASE + " approval ke liye bhej do na",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", GO_MESSAGES)
async def test_go_ahead_with_valid_codes_raises_the_ticket_at_once(message):
    chat, p2p = chat_for(message)
    result = await chat.say(message)
    assert names(p2p) == ["search", "estimate", "codes", "confirm"]
    assert "Project PRJ-101 / task T01 is valid" in result["answer"]
    assert "Shall I send the approval request?" not in result["answer"]
    # owner decision 2 Dec: a Hinglish message gets the Hinglish line (P2P's own texts stay English)
    done = ("isliye maine bhej diya: Ticket RT0000001 is raised" if hinglish.looks_hinglish(message)
            else "You asked me to send it for approval, so I did: Ticket RT0000001 is raised")
    assert done in result["answer"]
    assert chat.step["step"] == "raised" and "go_ahead_now" not in chat.step


@pytest.mark.asyncio
async def test_go_ahead_with_a_wrong_code_sends_nothing_and_says_why():
    message = BASE + ", send for approval"
    p2p = FakeP2P()
    p2p.code_answers = [P2PRefused(422, "wrong_code", "Project code PRJ-101 does not exist.", {"which": "project"})]
    chat, _ = chat_for(message, p2p)
    result = await chat.say(message)
    assert "confirm" not in names(p2p)
    assert "Project code PRJ-101 does not exist. Nothing was sent for approval." in result["answer"]
    assert chat.step["step"] == "need_codes" and "go_ahead_now" not in chat.step


@pytest.mark.asyncio
async def test_a_wrong_code_reply_asks_only_once():
    """P2.5 fix 6d: P2P's "Please check the task code." is the one ask; no second "Please give the correct code"."""
    message = BASE + ", send for approval"
    p2p = FakeP2P()
    p2p.code_answers = [P2PRefused(422, "wrong_code", "Task code T01 does not exist under project PRJ-101. Please "
                                                      "check the task code.", {"which": "task"})]
    chat, _ = chat_for(message, p2p)
    answer = (await chat.say(message))["answer"]
    assert answer.count("Please check the task code.") == 1 and "correct code" not in answer
    assert "connect you with finance support" in answer


@pytest.mark.asyncio
async def test_go_ahead_with_a_budget_hold_sends_nothing():
    message = BASE + " bhej do"
    p2p = FakeP2P()
    p2p.code_answers = [{"status": "on_hold_budget", "text": "Your request is on hold until the budget is arranged."}]
    chat, _ = chat_for(message, p2p)
    result = await chat.say(message)
    assert "confirm" not in names(p2p) and NOTHING in result["answer"]


NOTHING = "Nothing was sent for approval."


@pytest.mark.asyncio
async def test_go_ahead_when_confirm_is_refused_says_nothing_was_sent():
    message = BASE + ", send it"

    class ShortAtConfirm(FakeP2P):
        async def confirm(self, token, requisition_id):
            self._call("confirm", requisition_id=requisition_id)
            raise P2PRefused(409, "budget_short", "The project budget is short; the request is on hold.")

    chat, p2p = chat_for(message, ShortAtConfirm())
    result = await chat.say(message)
    assert "budget is short" in result["answer"] and result["answer"].endswith(NOTHING)
    assert "so I did" not in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [BASE + ", maybe send for approval", BASE + ", dekhte hain, bhej do",
                                     BASE + ", should I send it for approval?", BASE + ", don't send it yet",
                                     BASE + " and end this chat"])
async def test_unclear_or_negated_words_still_ask(message):
    chat, p2p = chat_for(message)
    result = await chat.say(message)
    assert "confirm" not in names(p2p)
    assert result["answer"].endswith("Shall I send the approval request?") and chat.step["step"] == "need_confirm"


@pytest.mark.asyncio
async def test_a_lead_time_warning_comes_first_even_with_a_go_ahead():
    """The requester decides about a date that is too soon; the go-ahead does not skip that question."""
    soon = "2099-01-01"
    message = "I need 2 laptops by 1 Jan 2099 for project PRJ-101 task T01, send it"
    from datetime import date
    llm = ScriptLLM({message: {**FACTS, "need_by": soon}}, {message: "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p))
    import app.pipeline.p2p_agent as agent
    real = agent._today
    agent._today = lambda: date(2098, 12, 30)          # 2 days before: less than the 5-day minimum lead time
    try:
        result = await chat.say(message)
    finally:
        agent._today = real
    assert chat.step["step"] == "confirm_date" and "confirm" not in names(p2p) and "codes" not in names(p2p)
    assert "go_ahead_now" not in chat.step and chat.step["pending_codes"]["project_code"] == "PRJ-101"
    assert result["actions"]


@pytest.mark.asyncio
async def test_go_ahead_at_the_codes_step():
    """Codes and the go-ahead in a later message ("PRJ-101 T01, bhej do") work the same way."""
    first = "I need 2 laptops by 15 Dec 2099"
    later = "PRJ-101 T01, bhej do"
    llm = ScriptLLM({first: {k: v for k, v in FACTS.items() if "code" not in k},
                     later: {"project_code": "PRJ-101", "task_code": "T01"}}, {first: "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p))
    await chat.say(first)
    assert chat.step["step"] == "need_codes"
    result = await chat.say(later)
    assert names(p2p)[-2:] == ["codes", "confirm"] and "so I did" in result["answer"]


def test_go_ahead_reader():
    yes = ["send for approval", "if the project code is correct then send for approval", "bhej do", "send it",
           "end for approval", "pls end it for approval", "sned for approval", "send for aproval", "go ahead",
           "approve ke liye bhej do na", "submit for approval"]
    no = ["end this chat", "maybe send it", "dekhte hain", "shayad bhej do", "send it to my desk",
          "don't send it", "mat bhejo", "send it?", "please send 2 laptops", "end", "send it later",
          "approach the partner", "I will think, soch ke batata hu"]
    for text in yes:
        assert hinglish.go_ahead(text), text
    for text in no:
        assert not hinglish.go_ahead(text), text
