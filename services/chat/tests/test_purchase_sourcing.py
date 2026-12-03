"""P1.7: items that are not in the catalogue, in the chat (owner decisions 25 and 26 Nov). Fake model and fake P2P.
Today is fixed at Wed 25 Nov 2026."""
from datetime import date

import pytest

from app.clients.p2p import P2PRefused
from app.pipeline import p2p_agent

from tests.test_purchase_flow import Chat, FakeP2P, ScriptLLM, make

TODAY = date(2026, 11, 25)
# English openers (owner decision 2 Dec: a Hinglish opener now gets Hinglish replies; these tests check the sourcing
# logic and its English texts; the Hinglish replies are covered in test_language.py and test_purchase_hinglish.py)
START = "I need 3 ergonomic chairs"
OFFER = ('I could not find "ergonomic chair" in the catalogue. Describe it in other words, or shall I ask '
         "procurement to source it?")
DRAFT_TEXT = ("Noted: 3 each Ergonomic chair (Mesh back, black). Your wanted date 2026-12-10 is noted for procurement; "
              "no delivery date can be promised before they find a vendor. Please give the project code and task code: "
              "the cost is charged to that project, and the partner who owns it approves it once procurement has "
              "found the cost.")
CODES_TEXT = ("Project PRJ-101 / task T01 is valid. The cost is charged to this project and needs approval from "
              "Asha Rao, the partner who owns it. Shall I send the request to procurement? They check whether the "
              "item can be sourced; the cost goes for approval once it is known.")


class SourcingP2P(FakeP2P):
    """No catalogue item matches "chair"; P2P's sourcing answers."""

    def __init__(self, tickets=None):
        super().__init__()
        self.tickets = tickets or []
        self.code_answers = [{"status": "codes_ok", "text": CODES_TEXT}]

    async def start_sourcing(self, token, **kw):
        self._call("sourcing", **kw)
        return {"requisition_id": "req-s1", "status": "draft", "source": "non_catalogue", "need_by": kw["need_by"],
                "delivery_location": kw.get("delivery_location") or "Head office: 1 MG Road",
                "text": DRAFT_TEXT}

    async def confirm(self, token, requisition_id):
        self._call("confirm", requisition_id=requisition_id)
        return {"created": True, "ticket_number": "RT0000007",
                "text": "Ticket RT0000007 is raised. Procurement checks whether the item can be sourced; you will be "
                        "told the cost before anything goes for approval."}

    async def my_tickets(self, token):
        self._call("my_tickets")
        return self.tickets

    async def confirm_cost(self, token, number):
        self._call("confirm_cost", number=number)
        return {"action": "confirmed", "ticket_number": number, "status": "awaiting_partner_approval",
                "text": f"{number} is sent to Asha Rao for approval."}

    async def cancel_ticket(self, token, number):
        self._call("cancel_ticket", number=number)
        return {"action": "cancelled", "ticket_number": number, "status": "cancelled",
                "text": f"Okay, {number} is cancelled. Procurement has been told."}


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: TODAY)


def calls(p2p, name) -> list[dict]:
    return [kw for n, kw in p2p.calls if n == name]


async def offered(facts: dict | None = None):
    llm = ScriptLLM({START: {"intent": "continue", "item": "ergonomic chair", "quantity": "3"}, **(facts or {})},
                    {START: "purchase_request"})
    p2p = SourcingP2P()
    chat = Chat(make(llm, p2p))
    result = await chat.say(START)
    return chat, llm, p2p, result


# ---------------------------------------------------------------- the offer
@pytest.mark.asyncio
async def test_not_found_asks_once_with_two_buttons():
    chat, _, p2p, result = await offered()
    assert result["answer"] == OFFER and chat.step["step"] == "offer_sourcing"
    assert [a["label"] for a in result["actions"]] == ["Ask procurement", "Describe again", "Cancel request"]
    assert calls(p2p, "sourcing") == [] and calls(p2p, "confirm") == []


@pytest.mark.asyncio
async def test_a_hinglish_opener_gets_the_hinglish_offer_and_its_two_buttons():
    """Owner fix 2 Dec: the other sourcing tests start in English; this one keeps the Hinglish opener."""
    hinglish_start = "mujhe 3 ergonomic chair chahiye"
    llm = ScriptLLM({hinglish_start: {"intent": "continue", "item": "ergonomic chair", "quantity": "3"}},
                    {hinglish_start: "purchase_request"})
    p2p = SourcingP2P()
    chat = Chat(make(llm, p2p))
    result = await chat.say(hinglish_start)
    assert result["answer"] == ('"ergonomic chair" catalogue mein nahi mila. Ise doosre shabdon mein bataiye, ya main '
                                'procurement se ise mangwane ko kahoon?')
    assert chat.step["step"] == "offer_sourcing" and chat.step["lang"] == "hinglish"
    assert [a["label"] for a in result["actions"]] == ["Procurement se poochein", "Dobara bataunga",
                                                       "Request cancel karein"]
    assert [a["reply"] for a in result["actions"]] == ["Ask procurement to source it", "I will describe it again",
                                                       "Cancel the purchase request"]   # replies stay English
    assert calls(p2p, "sourcing") == [] and calls(p2p, "confirm") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["Ask procurement to source it", "yes", "haan", "ok", "haan kar do"])
async def test_the_button_or_a_clear_yes_starts_sourcing_without_a_model_call(reply):
    chat, llm, p2p, _ = await offered()
    calls_before = llm.extract_calls
    result = await chat.say(reply)
    assert result["answer"].startswith("Okay, I will ask procurement to source ergonomic chair. Please tell me the "
                                       "specification")
    assert "no delivery date can be promised" in result["answer"]
    assert chat.step["step"] == "need_spec" and chat.step["source"] == "non_catalogue"
    assert chat.step["quantity"] == "3" and llm.extract_calls == calls_before


@pytest.mark.asyncio
async def test_describe_again_and_a_new_description_never_raise_a_ticket():
    chat, llm, p2p, _ = await offered({"office chare": {"intent": "continue", "item": "office chare"}})
    result = await chat.say("I will describe it again")
    assert result["answer"] == "Please describe the item in other words." and chat.step["step"] == "need_details"
    chat2, _, p2p2, _ = await offered({"office chare": {"intent": "continue", "item": "office chare"}})
    result = await chat2.say("office chare")                     # a typo is just a new description: searched again
    assert chat2.step["step"] == "offer_sourcing" and chat2.step["sourcing_item"] == "office chare"
    assert calls(p2p2, "sourcing") == [] and [c["q"] for c in calls(p2p2, "search")][-1] == "office chare"


# ---------------------------------------------------------------- collect, codes, confirm
@pytest.mark.asyncio
async def test_full_sourcing_dialog_without_estimate_or_verdict():
    spec_msg = "mesh back, black, 10 dec tak chahiye. kab tak aa jayega?"
    chat, llm, p2p, _ = await offered({
        spec_msg: {"intent": "continue", "specification": "Mesh back, black", "need_by": "2026-12-10",
                   "asks_delivery_time": True},
        "PRJ-101 T01": {"project_code": "PRJ-101", "task_code": "T01"}})
    await chat.say("Ask procurement to source it")
    result = await chat.say(spec_msg)
    assert result["answer"].startswith("Procurement shares the delivery time once they find a vendor; your wanted "
                                       "date is noted for them. " + DRAFT_TEXT)
    assert "should work" not in result["answer"] and "too soon" not in result["answer"]
    sent = calls(p2p, "sourcing")[0]
    assert (sent["item_name"], sent["specification"], sent["quantity"], sent["need_by"]) == (
        "ergonomic chair", "Mesh back, black", "3", "2026-12-10")
    assert calls(p2p, "estimate") == [] and chat.step["step"] == "need_codes"

    result = await chat.say("PRJ-101 T01")
    assert result["answer"] == CODES_TEXT and chat.step["step"] == "need_confirm"
    assert [a["label"] for a in result["actions"]] == ["Yes, send to procurement", "Cancel request"]
    calls_before = llm.extract_calls
    result = await chat.say(result["actions"][0]["reply"])          # the button: no model call
    assert "RT0000007" in result["answer"] and llm.extract_calls == calls_before
    assert calls(p2p, "confirm") == [{"requisition_id": "req-s1"}]


@pytest.mark.asyncio
async def test_a_reply_without_parsed_details_is_the_specification():
    chat, _, p2p, _ = await offered({"lumbar support, grey colour": {"intent": "continue"},
                                     "10 Dec": {"need_by": "2026-12-10"}})
    await chat.say("yes")
    result = await chat.say("lumbar support, grey colour")
    assert chat.step["specification"] == "lumbar support, grey colour" and chat.step["spec_given"]
    assert result["answer"].startswith("Please tell me the date you want it by.")
    await chat.say("10 Dec")
    assert calls(p2p, "sourcing")[0]["specification"] == "lumbar support, grey colour"


@pytest.mark.asyncio
async def test_none_means_no_specification():
    chat, _, p2p, _ = await offered({"none": {"intent": "continue"}, "10 Dec": {"need_by": "2026-12-10"}})
    await chat.say("yes")
    await chat.say("none")
    await chat.say("10 Dec")
    assert calls(p2p, "sourcing")[0]["specification"] is None


# ---------------------------------------------------------------- status: cost and buttons
WAITING = {"ticket_number": "RT0000007", "status": "awaiting_requester_confirmation", "quantity": "3", "unit": "each",
           "item_name": "Ergonomic chair", "source": "non_catalogue",
           "sourcing": {"status": "vendor_found", "total": "13500.00", "unit_price": "4500.00", "lead_time_days": 10},
           "customer_notes": [{"body": "Procurement found a vendor for RT0000007.", "created_at": "x"}]}
OPEN = {"ticket_number": "RT0000008", "status": "awaiting_procurement", "quantity": "1", "unit": "each",
        "item_name": "Standing desk", "source": "non_catalogue", "sourcing": {"status": "open"},
        "customer_notes": [{"body": "Procurement expects to share the details by 2026-12-02.", "created_at": "x"}]}
STATUS_Q = "mere request ka kya status h"


async def status_chat(tickets):
    p2p = SourcingP2P(tickets)
    chat = Chat(make(ScriptLLM({}, {STATUS_Q: "ticket_status"}), p2p))
    return chat, p2p, await chat.say(STATUS_Q)


@pytest.mark.asyncio
async def test_status_shows_the_cost_and_the_latest_procurement_update():
    chat, _, result = await status_chat([WAITING, OPEN])
    answer = result["answer"]
    # the question is Hinglish, so the list is Hinglish (owner decision 2 Dec); P2P's note stays as written
    assert answer.startswith("Aapki purchase requests:\n")
    assert "RT0000007: 3 each Ergonomic chair, aapke cost confirm karne ka intezaar." in answer
    assert "Cost ₹13,500 (GST alag se), order ke baad usual delivery 10 din" in answer
    assert "RT0000008: 1 each Standing desk, procurement ke source karne ka intezaar." in answer
    assert "Latest update: Procurement expects to share the details by 2026-12-02." in answer
    assert [a["label"] for a in result["actions"]] == ["Approval ke liye bhejein", "Request cancel karein"]
    assert [a["reply"] for a in result["actions"]] == ["Send RT0000007 for approval", "Cancel RT0000007"]
    assert chat.step == {"step": "confirm_cost", "ticket_number": "RT0000007",
                         "actions": result["actions"]}


@pytest.mark.asyncio
async def test_send_for_approval_and_cancel_buttons():
    chat, p2p, result = await status_chat([WAITING])
    sent = await chat.say(result["actions"][0]["reply"])
    assert sent["answer"] == "RT0000007 is sent to Asha Rao for approval." and chat.step is None
    assert calls(p2p, "confirm_cost") == [{"number": "RT0000007"}]

    chat, p2p, result = await status_chat([WAITING])
    stopped = await chat.say(result["actions"][1]["reply"])
    assert "cancelled" in stopped["answer"] and calls(p2p, "cancel_ticket") == [{"number": "RT0000007"}]


@pytest.mark.asyncio
async def test_a_budget_hold_is_shown_in_p2p_words():
    chat, p2p, result = await status_chat([WAITING])

    async def short(token, number):
        raise P2PRefused(409, "budget_short", "Project PRJ-101 does not have enough budget for this request.")

    p2p.confirm_cost = short
    answer = await chat.say(result["actions"][0]["reply"])
    assert answer["answer"].startswith("Project PRJ-101 does not have enough budget")


@pytest.mark.asyncio
async def test_no_buttons_when_nothing_waits_for_the_requester():
    chat, _, result = await status_chat([OPEN])
    assert result["actions"] == [] and chat.step is None


# ---------------------------------------------------------------- P1.7 manual test fixes 4 and 5
DESK = "I need 2 standing desks"
SHORT = "Shall I ask procurement to source standing desk?"
SLOTS = "20 dec tk chahiye aur ye h code - PRJ-101 T01"
DESK_CODES = ("Project PRJ-101 / task T01 is valid. The cost is charged to this project and needs approval from "
              "Asha Rao, the partner who owns it. Shall I send the request to procurement? They check whether the "
              "item can be sourced; the cost goes for approval once it is known.")


async def desk_offer(facts: dict | None = None):
    llm = ScriptLLM({DESK: {"intent": "continue", "item": "standing desk", "quantity": "2"}, **(facts or {})},
                    {DESK: "purchase_request"})
    p2p = SourcingP2P()
    p2p.code_answers = [{"status": "codes_ok", "text": DESK_CODES}]
    chat = Chat(make(llm, p2p))
    first = await chat.say(DESK)
    assert chat.step["step"] == "offer_sourcing" and chat.step["sourcing_item"] == "standing desk"
    assert first["answer"].startswith('I could not find "standing desk" in the catalogue.')
    return chat, llm, p2p


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["yes, please ask the procurement team", "haan procurement se mangwa do",
                                   "ok ask procurement", "yes source it", "Yes please, ask procurement."])
async def test_a_yes_with_extra_words_starts_sourcing_without_a_model_call(reply):
    chat, llm, p2p = await desk_offer()
    calls_before = llm.extract_calls
    result = await chat.say(reply)
    assert chat.step["step"] == "need_spec" and chat.step["item_name"] == "standing desk"
    assert result["answer"].startswith("Okay, I will ask procurement to source standing desk.")
    assert llm.extract_calls == calls_before


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["no, don't ask procurement", "procurement se mat mangwao",
                                   "nahi, procurement nahi", "not yet, I will check with procurement"])
async def test_a_negation_never_counts_as_yes(reply):
    chat, _, p2p = await desk_offer()
    result = await chat.say(reply)
    assert chat.step["step"] == "offer_sourcing" and result["answer"] == SHORT
    assert calls(p2p, "sourcing") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, facts, slot, value", [
    ("20 dec tk", {"need_by": "2026-12-20"}, "need_by", "2026-12-20"),
    ("20 dec tk", {}, "need_by", "2026-12-20"),                                    # the code reads the date
    ("20 dec tk", {"item": "20 dec tk", "need_by": "2026-12-20"}, "need_by", "2026-12-20"),   # the manual-test bug
    ("2 chahiye", {"quantity": "2"}, "quantity", "2"),
    ("deliver it to the Pune office", {"intent": "continue", "delivery_location": "Pune office"},
     "delivery_location", "Pune office"),
])
async def test_a_reply_with_only_slots_keeps_the_item_and_asks_again_in_short(reply, facts, slot, value):
    chat, _, p2p = await desk_offer({reply: facts})
    searches = len(calls(p2p, "search"))
    result = await chat.say(reply)
    assert result["answer"] == SHORT
    assert [a["label"] for a in result["actions"]] == ["Ask procurement", "Describe again", "Cancel request"]
    assert chat.step["step"] == "offer_sourcing" and chat.step["sourcing_item"] == "standing desk"
    assert chat.step[slot] == value and len(calls(p2p, "search")) == searches        # no new search


@pytest.mark.asyncio
async def test_date_and_codes_at_the_offer_are_kept():
    chat, _, p2p = await desk_offer({SLOTS: {"intent": "continue", "item": "20 dec tk", "need_by": "2026-12-20",
                                             "project_code": "PRJ-101", "task_code": "T01"}})
    result = await chat.say(SLOTS)
    assert result["answer"] == SHORT and chat.step["need_by"] == "2026-12-20"
    assert chat.step["pending_codes"] == {"project_code": "PRJ-101", "task_code": "T01"}


@pytest.mark.asyncio
async def test_the_same_item_again_is_not_a_new_description():
    again = "btaya toh mujhe 2 standing desk chahiye"
    chat, _, p2p = await desk_offer({again: {"intent": "continue", "item": "standing desk", "quantity": "2"}})
    searches = len(calls(p2p, "search"))
    result = await chat.say(again)
    assert result["answer"] == SHORT and len(calls(p2p, "search")) == searches
    plural = "standing desks chahiye"
    chat, _, p2p = await desk_offer({plural: {"intent": "continue", "item": "standing desks"}})
    assert (await chat.say(plural))["answer"] == SHORT                    # a simple plural is the same item


@pytest.mark.asyncio
async def test_different_item_words_run_a_new_search():
    other = "actually I need a monitor arm"
    chat, _, p2p = await desk_offer({other: {"intent": "continue", "item": "monitor arm"}})
    result = await chat.say(other)
    assert calls(p2p, "search")[-1]["q"] == "monitor arm"
    assert chat.step["sourcing_item"] == "monitor arm" and result["answer"].startswith('I could not find "monitor')


@pytest.mark.asyncio
async def test_full_dialog_where_date_and_codes_come_early_and_are_never_asked_again():
    chat, llm, p2p = await desk_offer({SLOTS: {"intent": "continue", "need_by": "2026-12-20",
                                               "project_code": "PRJ-101", "task_code": "T01"},
                                       "none": {"intent": "continue", "specification": "none"}})
    answers = [(await chat.say(SLOTS))["answer"]]
    started = await chat.say("haan procurement se mangwa do")
    answers.append(started["answer"])
    assert "specification" in started["answer"]
    assert "quantity" not in started["answer"] and "date you want" not in started["answer"]
    done = await chat.say("none")
    answers.append(done["answer"])
    sent = calls(p2p, "sourcing")[0]
    assert (sent["quantity"], sent["need_by"], sent["specification"]) == ("2", "2026-12-20", None)
    assert calls(p2p, "codes") == [{"project_code": "PRJ-101", "task_code": "T01"}]       # checked in the same turn
    assert done["answer"].endswith(DESK_CODES) and chat.step["step"] == "need_confirm"
    for text in answers:                                                                    # never asked again
        assert "Please give the project code" not in text and "Please give the" not in text


@pytest.mark.asyncio
async def test_need_spec_takes_date_and_codes_in_the_same_message():
    late = "20 dec tk aur ye lo code - PRJ-101 T01"
    chat, _, p2p, _ = await offered({"mesh back": {"intent": "continue"},
                                     late: {"intent": "continue", "need_by": "2026-12-20",
                                            "project_code": "PRJ-101", "task_code": "T01"}})
    await chat.say("yes")
    await chat.say("mesh back")                                     # the specification
    assert chat.step["specification"] == "mesh back"
    result = await chat.say(late)                                   # the date AND the codes
    assert calls(p2p, "sourcing")[0]["need_by"] == "2026-12-20"
    assert calls(p2p, "codes") == [{"project_code": "PRJ-101", "task_code": "T01"}]
    assert result["answer"].endswith(CODES_TEXT) and "Please give the project code" not in result["answer"]
    assert chat.step["step"] == "need_confirm"


@pytest.mark.asyncio
async def test_codes_before_the_specification_are_noted_and_checked_later():
    early = "PRJ-101 T01 hai code"
    chat, _, p2p, _ = await offered({early: {"intent": "continue", "project_code": "PRJ-101", "task_code": "T01"},
                                     "mesh back, 10 Dec": {"intent": "continue", "specification": "mesh back",
                                                           "need_by": "2026-12-10"}})
    await chat.say("yes")
    noted = await chat.say(early)
    assert "Noted PRJ-101 / T01" in noted["answer"] and "specification" in noted["answer"]
    assert chat.step.get("specification") is None                  # codes are not taken as the specification
    result = await chat.say("mesh back, 10 Dec")
    assert calls(p2p, "codes") == [{"project_code": "PRJ-101", "task_code": "T01"}]
    assert result["answer"].endswith(CODES_TEXT)


# ---------------------------------------------------------------- second manual-test round
@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["yes,usne puch lo", "haan unse pooch lo", "ok kar do", "Okay, go ahead",
                                   "theek hai, unse puch lo", "ji please", "yes 20 dec tk"])
async def test_a_reply_starting_with_yes_and_no_new_item_is_a_yes(reply):
    chat, llm, p2p = await desk_offer()
    calls_before = llm.extract_calls
    result = await chat.say(reply)
    assert chat.step["step"] == "need_spec", reply
    assert result["answer"].startswith("Okay, I will ask procurement to source standing desk.")
    assert llm.extract_calls == calls_before                       # no model call


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["yes but I need a monitor arm", "ok, actually a whiteboard",
                                   "haan nahi, ruko", "ok don't ask yet", "yes not now"])
async def test_a_yes_start_with_new_item_words_or_a_negation_is_not_a_yes(reply):
    chat, _, p2p = await desk_offer({reply: {"intent": "continue"}})
    await chat.say(reply)
    assert chat.step["step"] == "offer_sourcing", reply
    assert calls(p2p, "sourcing") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message, spec", [
    ("laser, colour -> 20 dec tk chahiye aur ye h code - PRJ-101 T01", "laser, colour"),
    ("A4 size, duplex and 20 Dec, codes PRJ-101 T01", "A4 size, duplex"),
    ("black mesh, by 20th aur code PRJ-101 T01", "black mesh"),
])
async def test_need_spec_mixed_message_keeps_the_specification(message, spec):
    chat, _, p2p = await desk_offer({message: {"intent": "continue", "need_by": "2026-12-20",
                                               "project_code": "PRJ-101", "task_code": "T01"}})
    await chat.say("haan procurement se mangwa do")
    result = await chat.say(message)
    sent = calls(p2p, "sourcing")[0]
    assert sent["specification"] == spec and sent["need_by"] == "2026-12-20"
    assert calls(p2p, "codes") == [{"project_code": "PRJ-101", "task_code": "T01"}]
    assert result["answer"].endswith(DESK_CODES) and "specification" not in result["answer"].lower()


@pytest.mark.asyncio
async def test_need_spec_message_with_only_date_and_codes_still_asks_for_the_specification():
    only = "20 dec tk chahiye aur ye h code - PRJ-101 T01"
    chat, _, p2p = await desk_offer({only: {"intent": "continue", "need_by": "2026-12-20",
                                            "project_code": "PRJ-101", "task_code": "T01"}})
    await chat.say("yes")
    result = await chat.say(only)
    assert chat.step["step"] == "need_spec" and calls(p2p, "sourcing") == []
    assert "specification" in result["answer"] and "Noted PRJ-101 / T01" in result["answer"]


def test_leftover_spec():
    facts = p2p_agent.p2p_extract.PurchaseFacts(quantity="3", need_by="2026-12-20", project_code="PRJ-101",
                                                task_code="T01")
    leftover = p2p_agent.RequestAgent._leftover_spec
    assert leftover("3 chahiye, 55 inch screen, 20 dec tk aur PRJ-101 T01", facts) == "55 inch screen"
    assert leftover("20 dec tk aur ye lo code - PRJ-101 T01", facts) == ""


def test_inr():
    assert p2p_agent.inr("13500.00") == "₹13,500"
    assert p2p_agent.inr("1234567.5") == "₹12,34,567.50"
