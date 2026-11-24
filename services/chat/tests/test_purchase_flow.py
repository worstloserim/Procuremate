"""The Request agent in the chat graph (Batch P1.5, docs/P2P_DESIGN.md section 4 stages 1-4).
Fake model and fake P2P: no Groq, no P2P service. Each test plays a chat: the step saved on one answer
(p2p_next) is given to the next message (p2p_step), exactly as the chat API does."""
import json

import pytest

from app.clients.p2p import P2PRefused, P2PUnavailable
from app.escalation import escalation_reason
from app.llm.provider import LLMClient, LLMResult
from app.llm.usage import Usage
from app.pipeline import p2p_agent
from app.pipeline.graph import ChatPipeline
from app.pipeline.guards import InputGuard
from app.settings import get_settings

from tests.test_llm_usage import collect
from tests.test_pipeline import FakeKnowledge, MemoryCache, person

FUTURE = "2099-12-15"
LAPTOP = {"item_code": "IT001", "name": "Laptop Dell 5440", "unit": "each", "lead_time_days": {"min": 5, "max": 7}}
LAPTOP_B = {"item_code": "IT002", "name": "Laptop HP 840", "unit": "each"}
ESTIMATE_TEXT = ("Estimated cost for 2 each of Laptop Dell 5440: about ₹1,60,000 (vendor prices give ₹1,44,000 to "
                 "₹1,60,000). Prices exclude GST. Please give the project code and task code: the amount is charged "
                 "to that project and needs the approval of the partner who owns it.")
APPROVER_TEXT = ("Project PRJ-101 / task T01 is valid. The cost is charged to this project and needs approval from "
                 "Asha Rao, the partner who owns it. Shall I send the approval request?")
EXTRACT = "You read an employee's chat message"


class ScriptLLM:
    """Intent and facts by message text. A list of facts is used in order (to test retries)."""

    def __init__(self, facts: dict, intents: dict | None = None):
        self.facts, self.intents = facts, intents or {}
        self.extract_calls, self.intent_calls, self.answer_calls = 0, 0, 0
        self.extract_prompts: list[str] = []      # the system prompt of each extraction (context checks)

    async def complete(self, messages, *, tier="heavy", json_mode=False, max_tokens=1500, user_input=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system.startswith(EXTRACT):
            self.extract_calls += 1
            self.extract_prompts.append(system)
            value = self.facts.get(user, {})
            if isinstance(value, list):
                value = value.pop(0)
            text = value if isinstance(value, str) else json.dumps(value)
            return LLMResult(text, "fake:light", 10, 5, 1)
        if system.startswith("You classify"):
            self.intent_calls += 1
            return LLMResult(json.dumps({"intent": self.intents.get(user, "finance_question"), "cacheable": True}),
                             "fake:light", 10, 5, 1)
        if system.startswith("You rewrite"):
            return LLMResult(messages[-1]["content"].split("Latest message:")[-1].strip(), "fake:light", 1, 1, 1)
        self.answer_calls += 1
        return LLMResult("In metro cities the hotel limit is Rs 6,500 per night [S1].", "fake:heavy", 100, 20, 1)


class FakeP2P:
    def __init__(self, items=None, down=False):
        self.items = [LAPTOP] if items is None else items
        self.down, self.calls, self.submitted = down, [], False
        self.code_answers: list = []          # P2PRefused or a dict; default: valid codes

    def _call(self, name, **kw):
        self.calls.append((name, kw))
        if self.down:
            raise P2PUnavailable("ConnectError")

    async def search_items(self, token, q):
        """Same rule as P2P /internal/items/search: every word, or its simple singular, in code or name."""
        self._call("search", q=q)
        words = [w.lower() for w in q.split() if len(w) >= 2] or [w.lower() for w in q.split()]

        def forms(w):
            out = {w}
            if len(w) > 3 and w.endswith("es"):
                out.add(w[:-2])
            if len(w) > 2 and w.endswith("s"):
                out.add(w[:-1])
            return out

        def hit(item):
            text = f"{item['item_code']} {item['name']}".lower()
            return all(any(f in text for f in forms(w)) for w in words)

        return [i for i in self.items if hit(i)][:10]

    async def change_delivery(self, token, requisition_id, delivery_location):
        self._call("delivery", requisition_id=requisition_id, delivery_location=delivery_location)
        if self.submitted:
            raise P2PRefused(409, "already_submitted", "This request is already raised as a ticket.")
        return {"requisition_id": requisition_id, "delivery_location": delivery_location,
                "text": f"Delivery address updated to {delivery_location}."}

    async def estimate(self, token, **kw):
        self._call("estimate", **kw)
        return {"requisition_id": "req-1", "status": "draft", "need_by": kw["need_by"],
                "delivery_location": kw.get("delivery_location") or "Head office: 1 MG Road", "text": ESTIMATE_TEXT}

    async def codes(self, token, requisition_id, project_code, task_code):
        self._call("codes", project_code=project_code, task_code=task_code)
        answer = self.code_answers.pop(0) if self.code_answers else {"status": "codes_ok", "text": APPROVER_TEXT}
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def confirm(self, token, requisition_id):
        self._call("confirm", requisition_id=requisition_id)
        return {"created": True, "ticket_number": "RT0000001",
                "text": "Ticket RT0000001 is raised and waits for partner approval."}


def make(llm, p2p, cache=None):
    s = get_settings()
    return ChatPipeline(settings=s, llm=llm, knowledge=FakeKnowledge(), cache=cache or MemoryCache(),
                        guard=InputGuard(s.guard_rules_path), p2p=p2p)


class Chat:
    """Plays one conversation: keeps the open step between messages like the API does."""

    def __init__(self, pipe, who=None, summary=None):
        self.pipe, self.who, self.step, self.summary = pipe, who or person("employee"), None, summary
        self.history: list[dict] = []

    async def say(self, text):
        result = await self.pipe.run(self.who, text, p2p_step=self.step, history=list(self.history[-6:]),
                                     summary=self.summary)
        self.step = result.get("p2p_next")
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": result["answer"]}]
        return result


START = "I need 2 laptops by 15 Dec 2099"
FACTS_START = {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": FUTURE}


@pytest.mark.asyncio
async def test_happy_path_from_item_to_rt_ticket():
    llm = ScriptLLM({START: FACTS_START,
                     "PRJ-101 and T01": {"project_code": "PRJ-101", "task_code": "T01"},
                     "yes please": {"intent": "confirm"}},
                    {START: "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p))

    first = await chat.say(START)
    assert first["status"] == "ANSWERED" and first["answer"].startswith(ESTIMATE_TEXT)
    assert "Delivery to: Head office" in first["answer"]                    # the default address is shown
    assert chat.step["step"] == "need_codes" and chat.step["requisition_id"] == "req-1"

    second = await chat.say("PRJ-101 and T01")
    assert second["answer"] == APPROVER_TEXT and "Asha Rao" in second["answer"]   # the project OWNER
    assert chat.step["step"] == "need_confirm"
    assert second["actions"][0]["label"] == "Yes, send for approval"

    third = await chat.say("yes please")
    assert "RT0000001" in third["answer"] and chat.step["step"] == "raised"  # only an address change is left
    assert third["actions"] == []
    assert [c[0] for c in p2p.calls] == ["search", "estimate", "codes", "confirm"]
    assert llm.intent_calls == 1                                             # answers go straight to the agent
    estimate = p2p.calls[1][1]
    assert estimate["item_code"] == "IT001" and estimate["quantity"] == "2" and estimate["need_by"] == FUTURE
    assert estimate["request_id"].startswith("chat-")


@pytest.mark.asyncio
async def test_missing_quantity_asks_only_for_the_quantity():
    msg = "I need a laptop by 15 Dec 2099"
    llm = ScriptLLM({msg: {"item": "laptop", "need_by": FUTURE}, "3": {"quantity": "3"}},
                    {msg: "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p))
    result = await chat.say(msg)
    assert "the quantity" in result["answer"] and "the item" not in result["answer"]
    assert "need-by" not in result["answer"] and chat.step["step"] == "need_details"
    assert "estimate" not in [c[0] for c in p2p.calls]
    result = await chat.say("3")
    assert chat.step["step"] == "need_codes" and p2p.calls[-1][1]["quantity"] == "3"


@pytest.mark.asyncio
async def test_several_items_are_offered_as_choices_and_the_choice_is_used():
    choice = "Laptop HP 840 (IT002)"
    llm = ScriptLLM({START: FACTS_START, choice: {"item": "Laptop HP 840"}}, {START: "purchase_request"})
    p2p = FakeP2P(items=[LAPTOP, LAPTOP_B])
    chat = Chat(make(llm, p2p))
    result = await chat.say(START)
    assert chat.step["step"] == "choose_item" and len(chat.step["options"]) == 2
    assert [a["reply"] for a in result["actions"][:2]] == ["Laptop Dell 5440 (IT001)", choice]
    await chat.say(choice)                                    # the button sends the item code
    assert chat.step["step"] == "need_codes"
    assert p2p.calls[-1] == ("estimate", {"request_id": p2p.calls[-1][1]["request_id"], "item_code": "IT002",
                                          "quantity": "2", "need_by": FUTURE, "delivery_location": None})


@pytest.mark.asyncio
async def test_a_past_date_is_refused_before_any_estimate():
    msg = "2 laptops by 1 Jan 2000"
    llm = ScriptLLM({msg: {"item": "laptop", "quantity": "2", "need_by": "2000-01-01"}}, {msg: "purchase_request"})
    p2p = FakeP2P()
    result = await Chat(make(llm, p2p)).say(msg)
    assert "today or later" in result["answer"]
    assert "estimate" not in [c[0] for c in p2p.calls]


async def _at_codes(llm_facts: dict, p2p: FakeP2P):
    llm = ScriptLLM({START: FACTS_START, **llm_facts}, {START: "purchase_request"})
    chat = Chat(make(llm, p2p))
    await chat.say(START)
    assert chat.step["step"] == "need_codes"
    return chat


@pytest.mark.asyncio
async def test_wrong_task_code_says_task_and_insisting_offers_finance_support():
    p2p = FakeP2P()
    p2p.code_answers = [P2PRefused(422, "wrong_code", "Task code T99 does not exist under project PRJ-101.",
                                   {"which": "task", "reason": "not_found"})]
    chat = await _at_codes({"PRJ-101 T99": {"project_code": "PRJ-101", "task_code": "T99"},
                            "T99 is correct": {"intent": "insist"}}, p2p)
    wrong = await chat.say("PRJ-101 T99")
    assert "Task code T99" in wrong["answer"] and chat.step["step"] == "need_codes"
    assert chat.step["project_code"] == "PRJ-101" and chat.step["task_code"] is None   # only the wrong one
    insist = await chat.say("T99 is correct")
    assert insist["status"] == "NEEDS_HUMAN" and escalation_reason(insist) == "user_requested"
    assert chat.step["step"] == "need_codes"                  # a correct code can still be given


@pytest.mark.asyncio
async def test_budget_hold_shows_no_figures_and_codes_can_be_given_again():
    hold = ("Project PRJ-101 does not have enough budget for this request, so the request is on hold until the "
            "partner who owns the project arranges funds.")
    p2p = FakeP2P()
    p2p.code_answers = [{"status": "on_hold_budget", "budget_ok": False, "text": hold}]
    chat = await _at_codes({"PRJ-101 T01": {"project_code": "PRJ-101", "task_code": "T01"}}, p2p)
    held = await chat.say("PRJ-101 T01")
    assert held["answer"].startswith(hold) and "₹" not in held["answer"]
    assert chat.step["step"] == "need_codes"
    again = await chat.say("PRJ-101 T01")
    assert again["answer"] == APPROVER_TEXT and chat.step["step"] == "need_confirm"


@pytest.mark.asyncio
async def test_self_approval_wording_comes_from_p2p():
    text = ("Project PRJ-101 / task T01 is valid. You own this project, so you approve this request yourself; it "
            "is marked as a self-approval in the audit trail. Shall I send the approval request?")
    p2p = FakeP2P()
    p2p.code_answers = [{"status": "codes_ok", "self_approval": True, "text": text}]
    chat = await _at_codes({"PRJ-101 T01": {"project_code": "PRJ-101", "task_code": "T01"}}, p2p)
    assert "self-approval" in (await chat.say("PRJ-101 T01"))["answer"]


@pytest.mark.asyncio
async def test_cancel_stops_the_dialog_without_calling_p2p():
    p2p = FakeP2P()
    chat = await _at_codes({"cancel it": {"intent": "cancel"}}, p2p)
    calls = len(p2p.calls)
    result = await chat.say("cancel it")
    assert result["answer"] == p2p_agent.STOPPED and chat.step is None and len(p2p.calls) == calls


@pytest.mark.asyncio
async def test_changing_the_topic_ends_the_dialog_and_answers_normally():
    question = "What is the hotel limit in Mumbai?"
    p2p = FakeP2P()
    chat = await _at_codes({question: {"intent": "other"}}, p2p)
    result = await chat.say(question)
    assert result["status"] == "ANSWERED" and "[S1]" in result["answer"]
    assert chat.step is None and result["citations"]


@pytest.mark.asyncio
async def test_p2p_down_is_a_clear_message_without_a_support_offer():
    llm = ScriptLLM({START: FACTS_START}, {START: "purchase_request"})
    result = await Chat(make(llm, FakeP2P(down=True))).say(START)
    assert result["status"] == "SERVICE_ERROR" and result["answer"] == p2p_agent.UNAVAILABLE
    assert escalation_reason(result) is None


@pytest.mark.asyncio
async def test_purchase_answers_are_never_cached():
    cache = MemoryCache()
    llm = ScriptLLM({START: FACTS_START}, {START: "purchase_request"})
    await Chat(make(llm, FakeP2P(), cache)).say(START)
    assert cache.data == {}


@pytest.mark.asyncio
async def test_bad_json_once_is_retried_and_the_flow_goes_on():
    llm = ScriptLLM({START: ["not json at all", FACTS_START]}, {START: "purchase_request"})
    chat = Chat(make(llm, FakeP2P()))
    await chat.say(START)
    assert llm.extract_calls == 2 and chat.step["step"] == "need_codes"


@pytest.mark.asyncio
async def test_bad_json_twice_asks_the_question_again_without_crashing():
    llm = ScriptLLM({START: ["nope", '{"intent": "maybe", "choice": "two"}']}, {START: "purchase_request"})
    p2p = FakeP2P()
    result = await Chat(make(llm, p2p)).say(START)
    assert llm.extract_calls == 2 and result["status"] == "ANSWERED"
    assert result["answer"].startswith(p2p_agent.NOT_UNDERSTOOD) and p2p.calls == []


@pytest.mark.asyncio
async def test_extraction_goes_through_the_provider_and_its_usage_row_is_labelled_purchase(monkeypatch):
    """The real middleware chain (guard, masking, fallback, token log), only the Groq call is faked."""
    client = LLMClient(InputGuard(get_settings().guard_rules_path))
    replies = [json.dumps({"intent": "purchase_request", "cacheable": False}), json.dumps(FACTS_START)]

    async def fake_groq(model, messages, json_mode, max_tokens):
        assert json_mode is True
        return replies.pop(0), Usage(50, 10, 60, 0)

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    rows = []
    async with collect(rows):
        result = await Chat(make(client, FakeP2P())).say(START)
    assert result["status"] == "ANSWERED"
    assert [r.step for r in rows] == ["classify", "purchase"]
    assert all(r.success and r.total_tokens == 60 for r in rows)


def test_new_intents_route_to_the_p2p_nodes():
    pipe = make(ScriptLLM({}), FakeP2P())
    route = pipe._after_classify
    assert route({"intent_label": "purchase_request"}) == "purchase"
    assert route({"intent_label": "ticket_status"}) == "p2p_status"
    assert route({"intent_label": "my_projects"}) == "p2p_projects"
    assert route({"intent_label": "finance_question"}) == "contextualize"   # rewrite only for search + cache
    assert route({"intent_label": "about_me"}) == "about_me"
