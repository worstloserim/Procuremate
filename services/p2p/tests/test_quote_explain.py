"""C4: the agent's on-demand explanation of the quote recommendation (owner decisions 29 Nov). Supervisor called
directly with the test session, a fake Identity and a fake Chat; every test rolls back.
World (test_finalise.build + recommended_world): 3 vendors; the cheapest usable quote is Rs 75,000 x 2 units."""
import ast
import json
import os
import pathlib
import re
import uuid

import pytest
from sqlalchemy import select

from app.agents import quote_explainer as X
from app.clients.chat import ChatBlocked, ChatUnavailable
from app.models import Selection
from tests.purchase_data import events
from tests.test_approval_api import api  # noqa: F401  (the api fixture)
from tests.test_finalise import build, recommended_world


class Chat:
    """Fake Chat with the C4 context keyword; records every call."""

    def __init__(self, *answers, down: bool = False, blocked: bool = False) -> None:
        self.answers, self.down, self.blocked, self.calls = list(answers), down, blocked, []

    async def llm_json(self, *, step, messages, untrusted_text, max_tokens=800, context=None):
        self.calls.append({"step": step, "messages": messages, "context": context, "max_tokens": max_tokens})
        if self.down:
            raise ChatUnavailable("status 503 llm_unavailable")
        if self.blocked:
            raise ChatBlocked("PROMPT_INJECTION")
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return {"text": answer if isinstance(answer, str) else json.dumps(answer), "model": "groq:fake-20b",
                "input_tokens": 700, "output_tokens": 90}


@pytest.fixture(autouse=True)
def chat_up():
    X._down_until = 0.0              # each test starts with Chat reachable
    yield
    X._down_until = 0.0


async def world(session, identity, tmp_path, monkeypatch):
    w = await build(session, identity, tmp_path, monkeypatch)
    await recommended_world(session, identity, w)
    w.selection = await session.scalar(select(Selection).where(Selection.rfq_id == w.rfq.id))
    assert w.selection.status == "recommended"
    w.facts = await X.facts(session, w.ticket, w.selection)
    w.code = w.facts["recommended"]["vendor_code"]
    return w


def good(w) -> dict:
    return {"explanation": f"{w.code} is recommended because its quote of Rs 1,50,000 excl. GST is the lowest of "
                           f"{w.facts['usable_quotes']} usable quotes. It can deliver within "
                           f"{w.facts['recommended']['delivery_days']} days, before the need-by date."}


# ---------------------------------------------------------------- facts
@pytest.mark.asyncio
async def test_the_facts_hold_no_personal_or_bank_data_and_stay_small(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    text = json.dumps(w.facts)
    if os.environ.get("C4_PRINT_FACTS"):            # owner addition 4: show what the model gets (pytest -s)
        print("\nFACTS_JSON\n" + json.dumps(w.facts, indent=2, ensure_ascii=False))
    assert len(text) <= X.MAX_FACTS_CHARS
    assert not re.search(r"@|\b\d{10}\b|\b[A-Z]{5}\d{4}[A-Z]\b|\b\d{2}[A-Z]{5}\d{4}[A-Z]\dZ\w\b", text)
    for key in ("email", "address", "gstin", "pan", "phone", "bank", "account", "ifsc", "quote_email"):
        assert key not in text.lower(), key
    assert w.facts["recommended"]["amount_excl_gst"] == "150000.00"
    assert set(w.facts["vendor_history"]) >= {w.code}


# ---------------------------------------------------------------- the check (owner addition 2)
@pytest.mark.asyncio
async def test_the_check_allows_only_numbers_dates_and_percentages_from_the_facts(session, identity, tmp_path,
                                                                                monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    f, code = w.facts, w.code
    need_by = f["need_by"]
    y, m, d = need_by.split("-")
    month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][int(m) - 1]
    assert X.check_text(good(w)["explanation"], f) is None
    assert X.check_text(f"{code} is lowest at ₹1,50,000.00 (excl. GST) and meets {int(d)} {month} {y}.", f) is None
    assert X.check_text(f"{code} is lowest at Rs 1,40,000.", f) == "number_not_in_facts"
    assert X.check_text(f"{code} is lowest at Rs.140000.", f) == "number_not_in_facts"
    assert X.check_text(f"{code} delivers by 1 Jan 2031.", f) == "date_not_in_facts"
    assert X.check_text(f"{code} delivers by 2031-01-01.", f) == "date_not_in_facts"
    assert X.check_text(f"{code} was on time in 87% of orders.", f) == "percent_not_in_facts"
    assert X.check_text("The lowest quote is Rs 1,50,000.", f) == "vendor_code_missing"
    assert X.check_text(f"{code} beats V9999.", f) == "unknown_code"
    assert X.check_text(f"{code} is best. It is cheap. It is fast. It is good.", f) == "sentences"
    assert X.check_text(f"{code} is best; mail sales@x.example.", f) == "email_or_url"
    assert X.check_text(f"{code} " + "is fine " * 80 + ".", f) == "too_long"


# ---------------------------------------------------------------- the flow
@pytest.mark.asyncio
async def test_a_checked_answer_is_stored_once_and_the_recommendation_never_changes(session, identity, tmp_path,
                                                                                  monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    before = (w.selection.recommended_quote_id, w.selection.status, w.selection.rule)
    chat = Chat(good(w))
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=chat)
    assert out["source"] == "ai" and out["stored"] is True and out["text"] == good(w)["explanation"]
    call = chat.calls[0]
    assert call["step"] == "p2p_quote_explain" and call["context"] == w.facts and call["max_tokens"] == X.MAX_TOKENS
    again = await X.explain(session, uuid.uuid4(), w.ticket.ticket_number, chat=chat)     # any finance agent
    assert again["cached"] is True and len(chat.calls) == 1                               # no second model call
    s = await session.get(Selection, w.selection.id, populate_existing=True)
    assert (s.recommended_quote_id, s.status, s.rule) == before
    assert s.explanation["facts_sha256"] == X.facts_sha256(w.facts)
    event = (await events(session, "p2p.quote_explained", ticket_number=w.ticket.ticket_number))[0]
    assert event["source"] == "ai" and "text" not in event and event["input_tokens"] == 700


@pytest.mark.asyncio
async def test_an_answer_that_fails_the_check_becomes_the_plain_text(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    out = await X.explain(session, w.agent, w.ticket.ticket_number,
                          chat=Chat({"explanation": f"Pick V9999 instead of {w.code}; it is Rs 1,20,000."}))
    assert out["source"] == "plain" and out["reason"] == "unknown_code" and out["stored"] is True
    assert out["text"].startswith(f"Recommended {w.code}.") and "V9999" not in out["text"]
    s = await session.get(Selection, w.selection.id, populate_existing=True)
    assert s.recommended_quote_id == w.selection.recommended_quote_id               # the AI changed nothing


@pytest.mark.asyncio
async def test_bad_json_twice_and_a_blocked_input_are_plain(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat("not json", "still not"))
    assert (out["source"], out["reason"]) == ("plain", "unparsed")
    w.selection.explanation = None
    await session.flush()
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w), blocked=True))
    assert (out["source"], out["reason"]) == ("plain", "input_blocked:PROMPT_INJECTION")


@pytest.mark.asyncio
async def test_chat_down_shows_plain_text_stores_nothing_and_stops_calling(session, identity, tmp_path,
                                                                          monkeypatch):
    """Owner addition 3: repeated clicks while Chat is down make no model call and store nothing."""
    w = await world(session, identity, tmp_path, monkeypatch)
    down = Chat(good(w), down=True)
    first = await X.explain(session, w.agent, w.ticket.ticket_number, chat=down)
    assert (first["source"], first["reason"], first["stored"]) == ("plain", "chat_unavailable", False)
    for _ in range(3):
        again = await X.explain(session, w.agent, w.ticket.ticket_number, chat=down)
        assert again["stored"] is False
    assert len(down.calls) == 1                                   # the clicks after the first one call nothing
    s = await session.get(Selection, w.selection.id, populate_existing=True)
    assert s.explanation is None
    assert await events(session, "p2p.quote_explained", ticket_number=w.ticket.ticket_number) == []
    X._down_until = 0.0                                           # the cool-down is over: it is tried again
    up = Chat(good(w))
    assert (await X.explain(session, w.agent, w.ticket.ticket_number, chat=up))["source"] == "ai"


@pytest.mark.asyncio
async def test_a_new_recommendation_does_not_show_the_old_explanation(session, identity, tmp_path, monkeypatch):
    w = await world(session, identity, tmp_path, monkeypatch)
    await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w)))
    other = next(c for c in w.selection.inputs if c["quote_id"] != str(w.selection.recommended_quote_id))
    w.selection.recommended_quote_id = uuid.UUID(other["quote_id"])
    await session.flush()
    assert X.explanation_view(w.selection) is None


@pytest.mark.asyncio
async def test_the_api_any_finance_agent_and_nobody_else(api, session, identity, tmp_path, monkeypatch):  # noqa: F811
    from app.api.tickets import get_chat
    from app.main import app
    w = await world(session, identity, tmp_path, monkeypatch)
    chat = Chat(good(w))
    app.dependency_overrides[get_chat] = lambda: chat
    n = w.ticket.ticket_number
    try:
        assert (await api("procurement").post(f"/tickets/{n}/rfq/explain")).status_code == 403
        assert (await api("finance_admin").post(f"/tickets/{n}/rfq/explain")).status_code == 403
        r = await api("finance_support_agent").post(f"/tickets/{n}/rfq/explain")     # not the assigned one
        assert r.status_code == 200 and r.json()["source"] == "ai", r.text
        detail = (await api("finance_support_agent").get(f"/tickets/{n}")).json()
        assert detail["rfq"]["selection"]["explanation"]["text"] == good(w)["explanation"]
    finally:
        app.dependency_overrides.pop(get_chat, None)


# ---------------------------------------------------------------- owner addition 1: readers get no context
def test_the_reader_steps_never_send_context():
    agents = pathlib.Path(__file__).resolve().parents[1] / "app" / "agents"
    for path in agents.glob("*.py"):
        if path.name == "quote_explainer.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "llm_json":
                assert "context" not in {k.arg for k in node.keywords}, path.name
