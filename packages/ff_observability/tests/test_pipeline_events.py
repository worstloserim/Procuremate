"""P5 pipeline monitor publisher: off = nothing, allow-list, caps, never raises, never waits."""
import asyncio
import json
import logging

import pytest

from ff_observability import pipeline_events as E
from ff_observability.request_id import set_request_id


@pytest.fixture(autouse=True)
def clean_state():
    E.reset()
    set_request_id("run-1")
    yield
    E.reset()
    set_request_id("-")


class FakeRedis:
    def __init__(self, fail=False, slow=False):
        self.sent, self.fail, self.slow, self.closed = [], fail, slow, False

    async def publish(self, channel, message):
        if self.slow:
            await asyncio.sleep(5)
        if self.fail:
            raise ConnectionError("redis down")
        self.sent.append((channel, json.loads(message)))

    async def aclose(self):
        self.closed = True


def test_off_sends_nothing_and_builds_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(E, "build_event", lambda *a, **k: called.append(1))
    E.emit("chat", "classify", "done", detail={"intent": "x"})
    assert called == [] and not E.is_enabled()


def test_event_shape_and_run_id_from_the_request_id():
    events = E.capture("chat")
    E.emit("chat", "classify", "done", ms=412, result="continue", detail={"intent": "finance_question"})
    (event,) = events
    assert event["v"] == 1 and event["graph"] == "chat" and event["run_id"] == "run-1"
    assert event["step"] == "classify" and event["state"] == "done" and event["ms"] == 412
    assert event["service"] == "chat" and event["ts"].endswith("+00:00")
    assert event["detail"] == {"intent": "finance_question"}


def test_no_request_id_unknown_graph_or_state_is_not_sent():
    events = E.capture()
    set_request_id("-")
    E.emit("chat", "classify", "done")
    set_request_id("run-2")
    E.emit("other", "x", "done")
    E.emit("chat", "x", "finished")
    assert events == []


def test_only_allowed_keys_pass_and_strings_and_lists_are_cut():
    events = E.capture()
    E.emit("rag", "rrf_fusion", "done", detail={
        "rows": [{"title": "T" * 500, "rank": 1, "content": "chunk text", "user_id": "u1"}] * 80,
        "answer": "the answer", "email": "a@b.example", "question": "q",
    })
    detail = events[0]["detail"]
    assert set(detail) == {"rows"}
    assert len(detail["rows"]) == E.MAX_ITEMS
    assert detail["rows"][0] == {"title": "T" * E.MAX_TEXT, "rank": 1}


def test_facts_are_passed_whole_but_capped():
    events = E.capture()
    facts = {"ticket": "RT0000001", "recommended": {"vendor_code": "V0001", "amount_excl_gst": "150000.00"}}
    E.emit("context", "facts_json", "done", detail={"facts": facts, "size": 90, "cap": 2800})
    E.emit("context", "facts_json", "done", detail={"facts": {"x": "y" * 4000}})
    assert events[0]["detail"]["facts"] == facts
    assert events[1]["detail"]["facts"] == {"too_large": True}


def test_a_too_large_event_keeps_only_a_trimmed_flag():
    events = E.capture()
    rows = [{"title": "t" * 120, "section": "s" * 120} for _ in range(50)]
    E.emit("rag", "rrf_fusion", "done", detail={"rows": rows})
    assert events[0]["detail"] == {"trimmed": True}


def test_a_broken_detail_never_raises():
    events = E.capture()
    E.emit("chat", "x", "done", detail={"best": float("nan"), "tokens": object()})
    assert events[0]["detail"] == {"best": None, "tokens": None}


@pytest.mark.asyncio
async def test_the_sender_publishes_on_the_channel():
    fake = FakeRedis()
    await E.start("knowledge", enabled=True, redis_url="redis://unused", client=fake)
    E.emit("rag", "keyword_search", "done", ms=14, detail={"hits": 4})
    await asyncio.sleep(0.05)
    await E.stop()
    channel, event = fake.sent[0]
    assert channel == "ff:pipeline:events" and event["detail"] == {"hits": 4} and event["service"] == "knowledge"
    assert fake.closed


@pytest.mark.asyncio
async def test_redis_down_or_slow_is_silent_and_logged_once(caplog):
    caplog.set_level(logging.WARNING)
    E._s.last_drop_log = 0.0
    for fake in (FakeRedis(fail=True), FakeRedis(slow=True)):
        await E.start("chat", enabled=True, redis_url="redis://unused", client=fake)
        E.emit("chat", "classify", "done")
        E.emit("chat", "classify", "done")
        await asyncio.sleep(E.SEND_TIMEOUT_S * 2 + 0.3)
        await E.stop()
    drops = [r for r in caplog.records if r.getMessage() == "pipeline_events_dropped"]
    assert len(drops) == 1                                    # at most once a minute


@pytest.mark.asyncio
async def test_a_full_queue_drops_instead_of_waiting(monkeypatch):
    monkeypatch.setattr(E, "QUEUE_SIZE", 2)
    await E.start("chat", enabled=True, redis_url="redis://unused", client=FakeRedis(slow=True))
    for _ in range(10):
        E.emit("chat", "classify", "done")                    # returns at once, never blocks
    assert E._s.queue.qsize() <= 2
    await E.stop()


@pytest.mark.asyncio
async def test_off_creates_no_client():
    await E.start("chat", enabled=False, redis_url="redis://127.0.0.1:1/0")
    assert E._s.client is None and E._s.task is None
