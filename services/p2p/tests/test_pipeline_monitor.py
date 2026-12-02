"""P5 pipeline monitor: the context layer of Explain sends codes, counts and the masked facts only.
Runs inside the rolled-back test transaction; no Redis (events are captured in a list)."""
import json
import uuid

import pytest
from ff_observability import pipeline_events
from ff_observability.request_id import set_request_id
from sqlalchemy import select

from app.agents import quote_explainer as X
from app.context import monitor as M
from app.models import Selection
from tests.test_quote_explain import Chat, good, world
from tests.test_quote_explain import chat_up  # noqa: F401  (autouse: Chat reachable)

CONTEXT_STEPS = ["ticket", "vendor", "item", "project", "decisions", "paid_orders", "mismatches_6m",
                 "vendor_history", "facts_json", "mask_and_cap", "explain_prompt", "light_model", "output_parser",
                 "check_text", "save_once", "run_end"]


@pytest.fixture
def events():
    set_request_id("run-" + uuid.uuid4().hex[:8])
    captured = pipeline_events.capture("p2p")
    yield captured
    pipeline_events.reset()
    set_request_id("-")


def done(events):
    return [e["step"] for e in events if e["state"] == "done"]


def detail(events, step):
    return next(e["detail"] for e in events if e["step"] == step and e["state"] == "done")


@pytest.mark.asyncio
async def test_explain_sends_the_context_layer_in_order(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)
    events.clear()                                           # world() built the facts once already
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w)))
    assert out["source"] == "ai" and out["stored"] is True
    assert done(events) == CONTEXT_STEPS
    assert {e["graph"] for e in events} == {"context"} and len({e["run_id"] for e in events}) == 1
    assert detail(events, "ticket")["code"] == w.ticket.ticket_number
    assert detail(events, "vendor")["code"] == w.code
    assert detail(events, "facts_json")["facts"] == w.facts            # the masked facts, as the model got them
    size = detail(events, "mask_and_cap")
    assert size["size"] == len(json.dumps(w.facts, ensure_ascii=False)) and size["cap"] == 2800
    assert detail(events, "light_model") == {"model": "groq:fake-20b", "input_tokens": 700, "output_tokens": 90,
                                             "attempt": 1}
    assert detail(events, "output_parser") == {"attempt": 1, "result": "ok"}
    assert detail(events, "check_text") == {"result": "ok"}
    assert detail(events, "save_once")["stored"] is True
    assert events[-1]["result"] == "stored"


@pytest.mark.asyncio
async def test_codes_only_outside_the_facts(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)
    events.clear()
    await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w)))
    outside = json.dumps([dict(e, detail={k: v for k, v in e["detail"].items() if k != "facts"}) for e in events])
    assert good(w)["explanation"] not in json.dumps(events)          # the model's answer is never sent
    assert str(w.agent) not in json.dumps(events)                    # no person's id
    assert "150000" not in outside                                   # amounts only inside the facts
    for name in [q.get("vendor_name") for q in [w.facts["recommended"], *w.facts["other_quotes"]]]:
        if name:
            assert name not in outside


@pytest.mark.asyncio
async def test_a_second_explain_is_the_cached_path(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)
    chat = Chat(good(w))
    await X.explain(session, w.agent, w.ticket.ticket_number, chat=chat)
    events.clear()
    again = await X.explain(session, uuid.uuid4(), w.ticket.ticket_number, chat=chat)
    assert again["cached"] is True
    assert done(events) == ["ticket", "vendor", "item", "project", "decisions", "cached", "save_once", "run_end"]
    assert events[-1]["result"] == "cached"


@pytest.mark.asyncio
async def test_a_failed_check_and_a_bad_json_retry_are_visible(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)
    events.clear()
    chat = Chat("not json", {"explanation": f"{w.code} costs Rs 1,40,000."})
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=chat)
    assert out["source"] == "plain"
    parsers = [e for e in events if e["step"] == "output_parser" and e["state"] == "done"]
    assert [p["result"] for p in parsers] == ["retry", "continue"]
    assert detail(events, "check_text") == {"result": "number_not_in_facts"}


@pytest.mark.asyncio
async def test_chat_down_ends_without_saving(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)
    events.clear()
    await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w), down=True))
    light = next(e for e in events if e["step"] == "light_model" and e["state"] == "done")
    assert light["result"] == "chat_unavailable"
    assert detail(events, "save_once")["stored"] is False and events[-1]["result"] == "not_stored"


@pytest.mark.asyncio
async def test_the_context_graph_names_decision_kinds_and_codes(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)
    events.clear()
    await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w)))
    kinds = {k["name"] for k in detail(events, "decisions")["kinds"]}
    assert "quote_recommended" in kinds
    assert w.code in detail(events, "vendor")["codes"]


@pytest.mark.asyncio
async def test_off_sends_nothing_and_reads_nothing_extra(session, identity, tmp_path, monkeypatch):
    pipeline_events.reset()
    set_request_id("run-off")
    w = await world(session, identity, tmp_path, monkeypatch)
    calls = []

    async def spy(*a, **k):
        calls.append(1)
    monkeypatch.setattr(M.CONTEXT, "_family", spy)
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w)))
    assert out["stored"] is True and calls == []
    set_request_id("-")


@pytest.mark.asyncio
async def test_a_broken_context_graph_never_breaks_explain(session, identity, tmp_path, monkeypatch, events):
    w = await world(session, identity, tmp_path, monkeypatch)

    async def boom(*a, **k):
        raise RuntimeError("monitor bug")
    monkeypatch.setattr(M.CONTEXT, "_family", boom)
    out = await X.explain(session, w.agent, w.ticket.ticket_number, chat=Chat(good(w)))
    assert out["stored"] is True
    s = await session.scalar(select(Selection).where(Selection.id == w.selection.id))
    assert s.explanation["source"] == "ai"
