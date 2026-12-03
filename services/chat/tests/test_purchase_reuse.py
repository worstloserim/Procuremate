"""Waiting for the partner and the same order again (owner decisions 2 Dec, live-test bug).

Agent tests: fake model and fake P2P, the step saved on each answer is given to the next message (as the chat API
does), and a StepLog stands in for memory.P2PDrafts (same pick_reusable rule). DB tests: memory.P2PDrafts on the
real PostgreSQL inside a rolled-back transaction (nothing stays in the dev DB)."""
import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app import memory
from app.llm.provider import InputBlocked, LLMResult
from app.models import Conversation, Message
from app.pipeline import p2p_agent, p2p_extract, p2p_texts as T
from tests.test_pipeline import person
from tests.test_purchase_flow import EXTRACT, LAPTOP, FakeP2P, ScriptLLM, make

TODAY = date(2026, 12, 2)            # a Wednesday: "next Friday" = 2026-12-11
NEXT_FRIDAY = "2026-12-11"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: TODAY)


class ContextLLM(ScriptLLM):
    """ScriptLLM that also takes the provider's context (the earlier request) and records it."""

    def __init__(self, facts, intents=None, block_context=False):
        super().__init__(facts, intents)
        self.contexts, self.block_context = [], block_context

    async def complete(self, messages, *, tier="heavy", json_mode=False, max_tokens=1500, user_input=None,
                       context=None):
        if messages[0]["content"].startswith(EXTRACT):
            self.contexts.append(context)
            if context is not None and self.block_context:
                raise InputBlocked("PROMPT_INJECTION")
        return await super().complete(messages, tier=tier, json_mode=json_mode, max_tokens=max_tokens,
                                      user_input=user_input)


class StepLog:
    """Stands in for memory.P2PDrafts: the steps saved on this user's answers, the same pick_reusable rule."""

    def __init__(self, days: int = 7):
        self.rows: list[tuple[dict | None, datetime]] = []
        self.days, self.clock = days, datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
        self.reads = 0

    def save(self, step):
        self.clock += timedelta(minutes=1)
        self.rows.append((step, self.clock))

    async def earlier(self, now=None):
        self.reads += 1
        now = now or self.clock
        recent = [(s, at) for s, at in reversed(self.rows) if at >= now - timedelta(days=self.days)]
        return memory.pick_reusable(recent)

    async def reused_elsewhere(self, request_id):
        return any(isinstance(s, dict) and s.get("reused_from") == request_id for s, _ in self.rows)


class Chat:
    """One chat window of one user; several windows can share the user's StepLog."""

    def __init__(self, pipe, who, log):
        self.pipe, self.who, self.log, self.step, self.history = pipe, who, log, None, []

    async def say(self, text):
        result = await self.pipe.run(self.who, text, p2p_step=self.step, history=list(self.history[-6:]),
                                     p2p_drafts=self.log)
        self.step = result.get("p2p_next")
        self.log.save(self.step)
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": result["answer"]}]
        return result


def calls(p2p, name):
    return [kw for n, kw in p2p.calls if n == name]


# ---------------------------------------------------------------- the live-test conversation
CONVERSATIONS = {
    "english": ["I need 2 laptops by next Friday", "deliver it to Delhi", "let me check with partner for it",
                "partner said no, drop it",
                "the partner agreed now, same order again, I will get the code from the partner",
                "same address and quantity as I told above"],
    "hinglish": ["I need 2 laptops by next Friday", "delhi m delivery chahiye", "let me check with partner for it",
                 "partner ne mna kr diya rhne do",
                 "meri baat ho gyi h ab dubara se same order h m partner se code leta hu",
                 "jo upr address aur quantity btayi thi vhi h"],
}


def scripted(msgs, smart: bool) -> ContextLLM:
    """smart: the model reads the new intents. Not smart: it says "continue" with no facts for messages 3, 5
    and 6, so only the plain-code fallbacks can catch them."""
    facts = {msgs[0]: {"intent": "continue", "item": "laptop", "quantity": "2", "need_by": NEXT_FRIDAY},
             msgs[1]: {"intent": "change_address", "delivery_location": "Delhi"},
             msgs[3]: {"intent": "cancel"}}
    if smart:
        facts.update({msgs[2]: {"intent": "wait"}, msgs[4]: {"intent": "reuse"}, msgs[5]: {"intent": "reuse"}})
    intents = {msgs[0]: "purchase_request", msgs[4]: "purchase_request"}
    return ContextLLM(facts, intents)


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["english", "hinglish"])
@pytest.mark.parametrize("smart", [True, False], ids=["model", "fallback"])
async def test_the_six_message_conversation(language, smart):
    msgs = CONVERSATIONS[language]
    p2p, log = FakeP2P(), StepLog()
    chat = Chat(make(scripted(msgs, smart), p2p), person("employee"), log)

    r1 = await chat.say(msgs[0])                                     # 1. estimate, codes asked
    assert chat.step["step"] == "need_codes" and chat.step["need_by"] == NEXT_FRIDAY
    first_request = chat.step["request_id"]
    assert "Please give the project code" in r1["answer"]

    r2 = await chat.say(msgs[1])                                     # 2. address changed
    assert r2["answer"].startswith("Delivery address updated to Delhi.")

    before = len(p2p.calls)
    r3 = await chat.say(msgs[2])                                     # 3. waiting: kept, nothing asked again
    assert r3["answer"] == ("Okay, I have kept your request: 2 × Laptop Dell 5440 (IT001), delivery to Delhi, "
                            "need-by 11 Dec 2026. Send me the project code and task code here any time.")
    assert "Please give the" not in r3["answer"] and len(p2p.calls) == before    # no P2P call
    assert chat.step["step"] == "need_codes" and chat.step["request_id"] == first_request

    r4 = await chat.say(msgs[3])                                     # 4. stopped
    assert r4["answer"] == p2p_agent.STOPPED and chat.step is None

    r5 = await chat.say(msgs[4])                                     # 5. the earlier request is offered
    if language == "hinglish":                                       # owner decision 2 Dec: Hinglish words -> Hinglish
        assert r5["answer"] == ("Aapki pichli request (2 Dec ki, approval ke liye nahi bheji gayi): 2 × Laptop Dell "
                                "5440 (IT001), delivery Delhi mein, need-by 11 Dec 2026. Kya ise dobara use karoon?")
        assert [a["label"] for a in r5["actions"]] == ["Yahi request use karein", "Nayi request shuru karein",
                                                       "Request cancel karein"]
    else:
        assert r5["answer"] == ("Your earlier request from 2 Dec (not sent for approval): 2 × Laptop Dell 5440 "
                                "(IT001), delivery to Delhi, need-by 11 Dec 2026. Shall I use it again?")
        assert [a["label"] for a in r5["actions"]] == ["Use this request", "Start a new one", "Cancel request"]
    assert "Please tell me the item" not in r5["answer"] and "item, quantity" not in r5["answer"]

    estimates = len(calls(p2p, "estimate"))
    r6 = await chat.say(msgs[5])                                     # 6. "vhi h" = use it
    assert "Please tell me" not in r6["answer"]
    assert chat.step["step"] == "need_codes" and "Please give the project code" in r6["answer"]
    new = calls(p2p, "estimate")[estimates:]
    assert len(new) == 1                                             # estimated again: today's prices
    assert new[0]["request_id"] != first_request and new[0]["item_code"] == "IT001"
    assert new[0]["quantity"] == "2" and new[0]["delivery_location"] == "Delhi" and new[0]["need_by"] == NEXT_FRIDAY
    assert chat.step["reused_from"] == first_request
    assert not chat.step.get("project_code") and not chat.step.get("task_code")   # codes are never copied


@pytest.mark.asyncio
async def test_the_earlier_request_goes_to_the_model_as_data_without_ids():
    msgs = CONVERSATIONS["english"]
    llm, log = scripted(msgs, True), StepLog()
    chat = Chat(make(llm, FakeP2P()), person("employee"), log)
    for text in msgs[:5]:
        await chat.say(text)
    sent = [c for c in llm.contexts if c]
    assert sent == [{"earlier_request": {"item": "Laptop Dell 5440", "quantity": "2", "need_by": NEXT_FRIDAY,
                                         "delivery_address": "Delhi"}}]
    assert "request_id" not in json.dumps(sent) and "IT001" not in json.dumps(sent)


@pytest.mark.asyncio
async def test_a_refused_earlier_block_is_dropped_and_the_message_is_still_read():
    msgs = CONVERSATIONS["english"]
    llm = scripted(msgs, True)
    llm.block_context = True
    log = StepLog()
    chat = Chat(make(llm, FakeP2P()), person("employee"), log)
    for text in msgs[:4]:
        await chat.say(text)
    r5 = await chat.say(msgs[4])
    assert r5["answer"].startswith("Your earlier request from 2 Dec")
    assert llm.contexts[-2:] == [llm.contexts[-2], None] and llm.contexts[-2] is not None


@pytest.mark.asyncio
async def test_waiting_at_the_confirm_step_keeps_the_yes_button():
    llm = ContextLLM({"I need 2 laptops by 15 Dec 2099": {"intent": "continue", "item": "laptop", "quantity": "2",
                                                           "need_by": "2099-12-15"},
                      "PRJ-101 T01": {"intent": "continue", "project_code": "PRJ-101", "task_code": "T01"},
                      "partner se puch ke batata hu": {"intent": "continue"}},
                     {"I need 2 laptops by 15 Dec 2099": "purchase_request"})
    p2p, log = FakeP2P(), StepLog()
    chat = Chat(make(llm, p2p), person("employee"), log)
    await chat.say("I need 2 laptops by 15 Dec 2099")
    await chat.say("PRJ-101 T01")
    assert chat.step["step"] == "need_confirm"
    r = await chat.say("partner se puch ke batata hu")
    assert r["answer"].endswith("Reply yes here any time to send it for approval.")
    assert r["actions"][0]["label"] == "Yes, send for approval" and not calls(p2p, "confirm")


# ---------------------------------------------------------------- double order (owner change b)
@pytest.mark.asyncio
async def test_the_old_chat_cannot_raise_a_ticket_after_the_draft_was_started_again_in_a_newer_chat():
    llm = ContextLLM({"I need 2 laptops by 15 Dec 2099": {"intent": "continue", "item": "laptop", "quantity": "2",
                                                           "need_by": "2099-12-15"},
                      "same order again": {"intent": "reuse"},
                      "PRJ-101 T01": {"intent": "continue", "project_code": "PRJ-101", "task_code": "T01"},
                      "yes": {"intent": "confirm"}},
                     {"I need 2 laptops by 15 Dec 2099": "purchase_request", "same order again": "purchase_request"})
    p2p, log, who = FakeP2P(), StepLog(), person("employee")
    pipe = make(llm, p2p)
    old, newer = Chat(pipe, who, log), Chat(pipe, who, log)
    await old.say("I need 2 laptops by 15 Dec 2099")
    old_request = old.step["request_id"]
    await newer.say("same order again")
    await newer.say(T.USE_EARLIER["reply"])
    assert newer.step["step"] == "need_codes" and newer.step["reused_from"] == old_request

    r = await old.say("PRJ-101 T01")                                  # the OLD chat goes on
    assert r["answer"] == "This request was started again in a newer chat. Please continue there."
    assert [a["label"] for a in r["actions"]] == ["Start a new one"]
    assert not calls(p2p, "codes") and not calls(p2p, "confirm")
    r = await old.say("yes")
    assert not calls(p2p, "confirm") and old.step is None             # never raised from the old chat
    again = Chat(pipe, who, log)
    again.step = {"step": "started_elsewhere", "request_id": "x"}
    r = await again.say(T.START_NEW["reply"])
    assert r["answer"].startswith("Please tell me the item, the quantity and the need-by date.")

    await newer.say("PRJ-101 T01")                                    # the newer chat raises it
    await newer.say("yes")
    assert len(calls(p2p, "confirm")) == 1
    assert newer.step["step"] == "raised" and newer.step["reused_from"] == old_request


@pytest.mark.asyncio
async def test_a_raised_request_is_not_offered_again():
    llm = ContextLLM({"I need 2 laptops by 15 Dec 2099": {"intent": "continue", "item": "laptop", "quantity": "2",
                                                           "need_by": "2099-12-15"},
                      "PRJ-101 T01": {"intent": "continue", "project_code": "PRJ-101", "task_code": "T01"},
                      "yes": {"intent": "confirm"}, "same order again": {"intent": "reuse"}},
                     {"I need 2 laptops by 15 Dec 2099": "purchase_request", "same order again": "purchase_request"})
    log = StepLog()
    chat = Chat(make(llm, FakeP2P()), person("employee"), log)
    for text in ("I need 2 laptops by 15 Dec 2099", "PRJ-101 T01", "yes"):
        await chat.say(text)
    assert chat.step["step"] == "raised"
    r = await chat.say("same order again")
    assert r["answer"].startswith("I could not find an earlier purchase request from the last 7 days.")


# ---------------------------------------------------------------- dates, window, merging
def _log_with_draft(need_by: str, at: datetime | None = None, **extra) -> StepLog:
    log = StepLog()
    step = {"step": "need_codes", "request_id": "chat-old", "item_code": "IT001", "item_name": "Laptop Dell 5440",
            "quantity": "2", "need_by": need_by, "delivery_location": "Delhi",
            "lead_time_days": {"min": 5, "max": 7}, "project_code": "PRJ-101", "task_code": "T01", **extra}
    log.rows.append((step, at or log.clock))
    return log


async def _offer_and_use(log, reply=T.USE_EARLIER["reply"], facts=None):
    llm = ContextLLM({"same order again": {"intent": "reuse"}, **(facts or {})},
                     {"same order again": "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p), person("employee"), log)
    offer = await chat.say("same order again")
    used = await chat.say(reply)
    return offer, used, chat, p2p


@pytest.mark.asyncio
async def test_an_expired_need_by_is_asked_again(monkeypatch):
    monkeypatch.setattr(p2p_agent, "_today", lambda: date(2026, 12, 8))
    log = _log_with_draft("2026-12-07")
    offer, used, chat, p2p = await _offer_and_use(log)
    assert "need-by 7 Dec 2026" in offer["answer"]
    assert used["answer"] == "The earlier need-by date (7 Dec 2026) has passed. Please tell me the need-by date."
    assert chat.step["step"] == "need_details" and chat.step["quantity"] == "2" and not chat.step.get("need_by")
    assert not calls(p2p, "estimate")


@pytest.mark.asyncio
async def test_a_need_by_that_is_now_too_soon_gets_the_lead_time_warning():
    log = _log_with_draft("2026-12-04")                    # today 2 Dec + 5 days lead time > 4 Dec
    _, used, chat, p2p = await _offer_and_use(log)
    assert chat.step["step"] == "confirm_date" and "may be too soon" in used["answer"]
    assert not calls(p2p, "estimate")


@pytest.mark.asyncio
async def test_a_draft_older_than_the_window_is_not_offered():
    log = _log_with_draft(NEXT_FRIDAY, at=datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc))   # 8 days before
    llm = ContextLLM({"same order again": {"intent": "reuse"}}, {"same order again": "purchase_request"})
    chat = Chat(make(llm, FakeP2P()), person("employee"), log)
    r = await chat.say("same order again")
    assert r["answer"] == ("I could not find an earlier purchase request from the last 7 days. Please tell me the "
                           "item, the quantity and the need-by date. You can also give a delivery location; "
                           "otherwise the company's default address is used.")


@pytest.mark.asyncio
async def test_what_this_message_says_wins_and_codes_are_never_copied():
    log = _log_with_draft(NEXT_FRIDAY)
    llm = ContextLLM({"same order but 3": {"intent": "reuse", "quantity": "3"}},
                     {"same order but 3": "purchase_request"})
    p2p = FakeP2P()
    chat = Chat(make(llm, p2p), person("employee"), log)
    offer = await chat.say("same order but 3")
    assert "3 × Laptop Dell 5440 (IT001)" in offer["answer"]
    await chat.say(T.USE_EARLIER["reply"])
    assert calls(p2p, "estimate")[0]["quantity"] == "3"
    assert not calls(p2p, "codes") and not chat.step.get("project_code")


@pytest.mark.asyncio
async def test_start_a_new_one_asks_from_zero():
    log = _log_with_draft(NEXT_FRIDAY)
    _, used, chat, p2p = await _offer_and_use(log, reply=T.START_NEW["reply"])
    assert used["answer"].startswith("Please tell me the item, the quantity and the need-by date.")
    assert chat.step["step"] == "need_details" and not chat.step.get("item_code") and not p2p.calls


@pytest.mark.asyncio
async def test_a_policy_question_reads_no_drafts():
    log = StepLog()
    llm = ContextLLM({}, {"What is the hotel limit?": "finance_question"})
    chat = Chat(make(llm, FakeP2P()), person("employee"), log)
    await chat.say("What is the hotel limit?")
    assert log.reads == 0


# ---------------------------------------------------------------- the plain-code fallbacks
@pytest.mark.parametrize("text,expected", [
    ("let me check with partner for it", True), ("partner se puch ke batata hu", True),
    ("code leke bhejta hu", True), ("I will send the codes later", True), ("PRJ-101 T01", False),
    ("don't wait, I will check", False), ("partner ne mna kr diya rhne do", False)])
def test_waits_for_someone(text, expected):
    from app.pipeline import hinglish
    assert hinglish.waits_for_someone(text) is expected


@pytest.mark.parametrize("text,strict,expected", [
    ("same order again", True, True), ("meri baat ho gyi h ab dubara se same order h", True, True),
    ("jo upr address aur quantity btayi thi vhi h", True, True), ("same address and quantity as I told above", True, True),
    ("vahi", False, True), ("vahi", True, False), ("same order nahi chahiye", True, False),
    ("I need 2 laptops", True, False)])
def test_refers_back(text, strict, expected):
    from app.pipeline import hinglish
    assert hinglish.refers_back(text, strict=strict) is expected


def test_pick_reusable_rules():
    at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    draft = {"step": "need_codes", "request_id": "a", "item_code": "IT001", "quantity": "2"}
    assert memory.pick_reusable([(draft, at)])["request_id"] == "a"
    assert memory.pick_reusable([({"step": "raised", "request_id": "a"}, at), (draft, at)]) is None
    assert memory.pick_reusable([({"step": "need_codes", "request_id": "b", "reused_from": "a"}, at),
                                 (draft, at)]) is None                    # b has no item yet, a is done
    assert memory.pick_reusable([({"step": "need_details", "request_id": "c"}, at), (None, at)]) is None
    non_cat = {"step": "need_codes", "request_id": "d", "source": "non_catalogue", "item_name": "Gold pen",
               "quantity": "1"}
    assert memory.pick_reusable([(non_cat, at)])["item_name"] == "Gold pen"


def test_texts_are_in_one_place():
    assert T.draft_line({"item_name": "Laptop", "item_code": "IT001", "quantity": "2",
                         "delivery_location": "x" * 80, "need_by": "2026-12-11"}) == (
        "2 × Laptop (IT001), delivery to " + "x" * 59 + "…, need-by 11 Dec 2026")
    assert p2p_extract.ASKED["offer_earlier"]


# ---------------------------------------------------------------- memory.P2PDrafts on the real PostgreSQL
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


async def _message(session, user_id, step, at, conversation=None):
    if conversation is None:
        conversation = Conversation(user_id=user_id, title="P5b test")
        session.add(conversation)
        await session.flush()
    session.add(Message(conversation_id=conversation.id, user_id=user_id, role="assistant", content="x",
                        p2p_step=step, created_at=at))
    await session.flush()
    return conversation


def _draft(request_id, **extra):
    return {"step": "need_codes", "request_id": request_id, "item_code": "IT001", "item_name": "Laptop",
            "quantity": "2", "need_by": "2026-12-11", **extra}


@pytest.mark.asyncio
async def test_db_only_the_users_own_recent_draft_is_offered(session):
    me, other = uuid.uuid4(), uuid.uuid4()
    await _message(session, other, _draft("theirs"), NOW - timedelta(minutes=1))      # newer, another user
    await _message(session, me, _draft("mine-old"), NOW - timedelta(days=8))          # outside 7 days
    chat = await _message(session, me, _draft("mine"), NOW - timedelta(days=2))
    await _message(session, me, None, NOW - timedelta(days=1), chat)                  # SQL NULL step
    found = await memory.P2PDrafts(session, me, 7).earlier(NOW)
    assert found["request_id"] == "mine" and found["at"].startswith((NOW - timedelta(days=2)).date().isoformat())
    assert await memory.P2PDrafts(session, uuid.uuid4(), 7).earlier(NOW) is None      # a user with nothing
    assert (await memory.P2PDrafts(session, other, 7).earlier(NOW))["request_id"] == "theirs"


@pytest.mark.asyncio
async def test_db_a_draft_older_than_the_window_is_not_offered(session):
    me = uuid.uuid4()
    await _message(session, me, _draft("old"), NOW - timedelta(days=7, minutes=1))
    assert await memory.P2PDrafts(session, me, 7).earlier(NOW) is None


@pytest.mark.asyncio
async def test_db_raised_and_reused_drafts_are_not_offered_and_reuse_is_seen_from_the_old_chat(session):
    me, other = uuid.uuid4(), uuid.uuid4()
    await _message(session, me, _draft("a"), NOW - timedelta(hours=3))
    await _message(session, me, {"step": "raised", "request_id": "b", "reused_from": "a"}, NOW - timedelta(hours=1))
    drafts = memory.P2PDrafts(session, me, 7)
    assert await drafts.earlier(NOW) is None
    assert await drafts.reused_elsewhere("a") is True and await drafts.reused_elsewhere("b") is False
    await _message(session, other, _draft("c", reused_from="z"), NOW)
    assert await drafts.reused_elsewhere("z") is False                                # another user's step


@pytest.mark.asyncio
async def test_db_the_c0006_index_serves_the_draft_query(session):
    """The migration's own SQL runs inside this rolled-back transaction (DDL is transactional in PostgreSQL), so
    the check works before docker_up applies c0006 and leaves nothing behind. With sequential scans off, the
    planner must be able to use the partial index: the query's predicate matches the index's."""
    import importlib.util
    import pathlib
    from sqlalchemy import text
    from sqlalchemy.dialects import postgresql
    path = pathlib.Path(__file__).parents[1] / "migrations" / "versions" / "c0006_messages_user_p2p_index.py"
    spec = importlib.util.spec_from_file_location("c0006", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    await session.execute(text(module.INDEX_SQL))
    await session.execute(text("SET LOCAL enable_seqscan = off"))
    drafts = memory.P2PDrafts(session, uuid.uuid4(), 7)
    from sqlalchemy import select
    query = (select(Message.p2p_step, Message.created_at).where(*drafts._mine(),
             Message.created_at >= NOW - timedelta(days=7)).order_by(Message.created_at.desc()).limit(50))
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    plan = "\n".join(r[0] for r in (await session.execute(text("EXPLAIN " + sql))).all())
    assert "idx_messages_user_p2p" in plan, plan
