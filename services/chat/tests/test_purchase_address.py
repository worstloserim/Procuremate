"""P1.5 fixes found in the manual test.
A) plural item words; B) changing the delivery address at any step before the ticket is raised;
C) the purchase AI step sees the chat's context (summary, recent messages, current slots)."""
from datetime import date

import pytest

from app.clients.p2p import P2PRefused
from app.pipeline import p2p_agent
from app.pipeline.p2p_extract import HISTORY_CHARS, build_messages

from tests.test_purchase_flow import (APPROVER_TEXT, FACTS_START, FUTURE, LAPTOP, LAPTOP_B, START, Chat, FakeP2P,
                                      ScriptLLM, make)

HOME = "Flat 12, Green Park, Delhi"
CODES = {"project_code": "PRJ-101", "task_code": "T01"}


async def chat_at(step: str, facts: dict, p2p: FakeP2P | None = None, summary=None):
    """A chat whose open step is need_codes or need_confirm (laptop x2, codes PRJ-101/T01 at need_confirm)."""
    llm = ScriptLLM({START: FACTS_START, "PRJ-101 T01": CODES, **facts}, {START: "purchase_request"})
    p2p = p2p or FakeP2P()
    chat = Chat(make(llm, p2p), summary=summary)
    await chat.say(START)
    if step == "need_confirm":
        await chat.say("PRJ-101 T01")
    assert chat.step["step"] == step
    return chat, llm, p2p


# ---------------------------------------------------------------- A) plural item words
@pytest.mark.asyncio
async def test_plural_words_find_the_item_in_the_fake_too():
    p2p = FakeP2P(items=[LAPTOP, LAPTOP_B, {"item_code": "SV-01", "name": "AC repair", "unit": "job"}])
    assert [i["item_code"] for i in await p2p.search_items("t", "laptops")] == ["IT001", "IT002"]
    assert [i["item_code"] for i in await p2p.search_items("t", "dell laptops")] == ["IT001"]
    assert [i["item_code"] for i in await p2p.search_items("t", "AC repairs")] == ["SV-01"]
    assert await p2p.search_items("t", "printer") == []


def test_extraction_prompt_asks_for_the_singular_base_noun():
    system = build_messages("I need 2 laptops", None, None, date(2026, 11, 24))[0]["content"]
    assert '"laptops" -> "laptop"' in system


# ---------------------------------------------------------------- B) delivery address
@pytest.mark.asyncio
async def test_address_change_at_need_codes_keeps_the_step_and_asks_the_same_question():
    chat, _, p2p = await chat_at("need_codes", {"deliver to Flat 12": {"intent": "change_address",
                                                                       "delivery_location": HOME}})
    result = await chat.say("deliver to Flat 12")
    assert result["answer"] == f"Delivery address updated to {HOME}. Please give the project code and task code."
    assert chat.step["step"] == "need_codes" and chat.step["delivery_location"] == HOME
    assert (chat.step["item_code"], chat.step["quantity"]) == ("IT001", "2")
    assert p2p.calls[-1] == ("delivery", {"requisition_id": "req-1", "delivery_location": HOME})
    assert result["actions"] == [p2p_agent.CANCEL]


@pytest.mark.asyncio
async def test_address_change_at_need_confirm_keeps_codes_and_buttons():
    chat, _, _ = await chat_at("need_confirm", {"send it to my home: Flat 12, Green Park, Delhi":
                                                {"intent": "change_address", "delivery_location": HOME}})
    result = await chat.say("send it to my home: Flat 12, Green Park, Delhi")
    assert result["answer"] == f"Delivery address updated to {HOME}. Shall I send the approval request?"
    assert chat.step["step"] == "need_confirm"
    assert (chat.step["project_code"], chat.step["task_code"]) == ("PRJ-101", "T01")
    assert result["actions"][0]["label"] == "Yes, send for approval"


@pytest.mark.asyncio
async def test_address_asked_then_given():
    chat, _, p2p = await chat_at("need_codes", {"can share the address for the delivery":
                                                {"intent": "change_address"}})
    asked = await chat.say("can share the address for the delivery")
    assert asked["answer"] == "Please share the new delivery address."
    assert chat.step["step"] == "need_codes" and chat.step["awaiting_address"] is True
    given = await chat.say(HOME)                          # facts {}: the message itself is the address
    assert given["answer"].startswith(f"Delivery address updated to {HOME}.")
    assert "awaiting_address" not in chat.step and chat.step["step"] == "need_codes"
    assert p2p.calls[-1][1]["delivery_location"] == HOME


@pytest.mark.asyncio
async def test_before_the_estimate_the_address_is_only_a_slot():
    msg = "I need a laptop by 15 Dec 2099"
    llm = ScriptLLM({msg: {"item": "laptop", "need_by": FUTURE},
                     "deliver to my home": {"intent": "change_address", "delivery_location": HOME},
                     "2": {"quantity": "2"}}, {msg: "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p))
    await chat.say(msg)
    result = await chat.say("deliver to my home")
    assert result["answer"].startswith(f"Delivery address updated to {HOME}. Please tell me the quantity")
    assert "delivery" not in [c[0] for c in p2p.calls]   # no request in P2P yet
    await chat.say("2")
    assert p2p.calls[-1][0] == "estimate" and p2p.calls[-1][1]["delivery_location"] == HOME


@pytest.mark.asyncio
async def test_already_submitted_gives_the_finance_support_message():
    p2p = FakeP2P()
    chat, _, _ = await chat_at("need_codes", {"new address please: Flat 12": {"intent": "change_address",
                                                                              "delivery_location": HOME}}, p2p)
    p2p.submitted = True                                  # raised meanwhile (for example in another chat)
    result = await chat.say("new address please: Flat 12")
    assert result["answer"] == p2p_agent.RAISED_ADDRESS.format(ticket="request") and chat.step is None


@pytest.mark.asyncio
async def test_after_the_ticket_an_address_change_is_not_made_here():
    chat, _, p2p = await chat_at("need_confirm", {"yes": {"intent": "confirm"},
                                                  "deliver it to my home": {"intent": "change_address"}})
    await chat.say("yes")
    calls = len(p2p.calls)
    result = await chat.say("deliver it to my home")
    assert result["answer"] == ("Your request RT0000001 is already raised; finance support will update the address "
                                "on the ticket.")
    assert len(p2p.calls) == calls and chat.step is None


@pytest.mark.asyncio
async def test_after_the_ticket_other_messages_go_the_normal_way():
    question = "What is the hotel limit in Mumbai?"
    chat, _, _ = await chat_at("need_confirm", {"yes": {"intent": "confirm"}, question: {"intent": "other"}})
    await chat.say("yes")
    result = await chat.say(question)
    assert "[S1]" in result["answer"] and chat.step is None


@pytest.mark.asyncio
async def test_a_real_other_question_still_ends_the_dialog():
    question = "What is the hotel limit in Mumbai?"
    chat, _, p2p = await chat_at("need_codes", {question: {"intent": "other"}})
    result = await chat.say(question)
    assert result["status"] == "ANSWERED" and "[S1]" in result["answer"] and chat.step is None
    assert "delivery" not in [c[0] for c in p2p.calls]


# ---------------------------------------------------------------- D6) after an address change, codes still work
NEW_ADDRESS_MSG = "please also update the delivery address also - 193 rps colony south delhi 110062"
NEW_ADDRESS = "193 rps colony south delhi 110062"
COPIED = {"intent": "change_address", "delivery_location": "193 rps colony south delhi110062"}  # a model copying


async def after_address_change(facts: dict, p2p: FakeP2P | None = None):
    p2p = p2p or FakeP2P()
    chat, llm, p2p = await chat_at("need_codes", {NEW_ADDRESS_MSG: {"intent": "change_address",
                                                                    "delivery_location": NEW_ADDRESS}, **facts}, p2p)
    first = await chat.say(NEW_ADDRESS_MSG)
    assert first["answer"].startswith(f"Delivery address updated to {NEW_ADDRESS}.")
    return chat, llm, p2p


def deliveries(p2p) -> int:
    return sum(1 for name, _ in p2p.calls if name == "delivery")


@pytest.mark.asyncio
async def test_wrong_task_code_after_an_address_change_is_checked_as_a_code():
    p2p = FakeP2P()
    p2p.code_answers = [P2PRefused(422, "wrong_code", "Task code T99 does not exist under project PRJ-101.",
                                   {"which": "task", "reason": "not_found"})]
    chat, llm, p2p = await after_address_change(
        {"PRJ-101 T99": {**COPIED, "project_code": "PRJ-101", "task_code": "T99"}}, p2p)
    result = await chat.say("PRJ-101 T99")
    assert "Task code T99" in result["answer"] and "Delivery address updated" not in result["answer"]
    assert p2p.calls[-1] == ("codes", {"project_code": "PRJ-101", "task_code": "T99"})
    assert deliveries(p2p) == 1
    prompt = llm.extract_prompts[-1]                   # the real context was in the prompt
    assert f"delivery address={NEW_ADDRESS}" in prompt and f"user: {NEW_ADDRESS_MSG}" in prompt
    assert "Fill every field ONLY from the latest message" in prompt


@pytest.mark.asyncio
async def test_codes_written_out_after_an_address_change_reach_the_approver_step():
    msg = "project code - PRJ-101, task code - T01"
    chat, _, p2p = await after_address_change({msg: {**COPIED, "project_code": "PRJ-101", "task_code": "T01"}})
    result = await chat.say(msg)
    assert result["answer"] == APPROVER_TEXT and chat.step["step"] == "need_confirm"
    assert chat.step["delivery_location"] == NEW_ADDRESS and deliveries(p2p) == 1


@pytest.mark.asyncio
async def test_the_same_address_again_changes_nothing():
    msg = "deliver to 193 RPS Colony, South Delhi 110062 please"
    chat, _, p2p = await after_address_change({msg: COPIED})
    result = await chat.say(msg)
    assert deliveries(p2p) == 1                                   # no second update call (so no event in P2P)
    assert "Delivery address updated" not in result["answer"]
    assert result["answer"] == "Please give the project code and task code." and chat.step["step"] == "need_codes"


# ---------------------------------------------------------------- C) context for the AI step
@pytest.mark.asyncio
async def test_after_the_estimate_deliver_home_is_an_address_change_with_context():
    summary = "The employee asked about laptop purchases for the Mumbai office."
    chat, llm, _ = await chat_at("need_codes", {"deliver it to my home instead": {"intent": "change_address"}},
                                 summary=summary)
    result = await chat.say("deliver it to my home instead")
    assert result["answer"] == "Please share the new delivery address."
    assert (chat.step["item_code"], chat.step["quantity"], chat.step["need_by"]) == ("IT001", "2", FUTURE)
    prompt = llm.extract_prompts[-1]
    assert summary in prompt                                              # this chat's summary
    assert f"user: {START}" in prompt and "assistant: Estimated cost" in prompt   # recent messages
    assert "step=need_codes" in prompt and "item=Laptop Dell 5440 (IT001)" in prompt and "quantity=2" in prompt
    assert "delivery address=Head office" in prompt                       # current slots


@pytest.mark.asyncio
async def test_yes_go_ahead_at_need_confirm_confirms():
    chat, llm, p2p = await chat_at("need_confirm", {"yes go ahead": {"intent": "confirm"}})
    result = await chat.say("yes go ahead")
    assert "RT0000001" in result["answer"] and p2p.calls[-1][0] == "confirm"
    assert "project code=PRJ-101" in llm.extract_prompts[-1]


def test_history_is_capped():
    long = [{"role": "user", "content": "x" * 5000}] * 20
    system = build_messages("hi", "need_codes", None, date(2026, 11, 24),
                            history=long, summary="s" * 5000)[0]["content"]
    assert system.count("user: ") == 6 and "x" * (HISTORY_CHARS + 1) not in system
    assert "s" * 601 not in system
