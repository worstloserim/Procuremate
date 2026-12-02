"""P5 pipeline monitor in Chat: step events from the graph, the per-viewer filter, the graph and stream endpoints.
No Redis (the publisher captures events in a list; the stream gets a fake subscription), no Groq, no Knowledge."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from ff_auth import RoleGrant, UserPrincipal
from ff_observability import pipeline_events
from ff_observability.request_id import set_request_id

from app.api import pipeline as api
from app.core import wiring
from app.core.auth import auth
from app.main import app
from app.pipeline import monitor
from app.settings import get_settings
from tests.test_pipeline import CHUNK, FakeKnowledge, FakeLLM, make, person

QUESTION = "What is the hotel limit in Mumbai?"


@pytest.fixture
def events():
    set_request_id("run-" + uuid.uuid4().hex[:8])
    captured = pipeline_events.capture("chat")
    yield captured
    pipeline_events.reset()
    set_request_id("-")


def steps_of(events, graph, state="done"):
    return [e["step"] for e in events if e["graph"] == graph and e["state"] == state]


# ---------------------------------------------------------------- graph events
@pytest.mark.asyncio
async def test_a_rag_answer_sends_every_step_running_then_done(events):
    pipe, _, _, _ = make()
    result = await pipe.run(person("employee"), QUESTION)
    assert result["status"] == "ANSWERED"
    assert steps_of(events, "chat") == ["input_guard", "classify", "contextualize", "cache_lookup", "retrieve",
                                        "evidence_check", "generate", "output_validate", "cache_store", "respond",
                                        "run_end"]
    assert steps_of(events, "chat", "running") == steps_of(events, "chat")[:-1]
    assert steps_of(events, "rag") == ["evidence_check", "answer_prompt", "groq_generate", "output_validate"]
    assert {e["run_id"] for e in events} == {events[0]["run_id"]}
    done = {e["step"]: e for e in events if e["graph"] == "chat" and e["state"] == "done"}
    assert done["classify"]["detail"]["intent"] == "finance_question"
    assert done["cache_lookup"]["detail"] == {"cache": "miss", "tokens": None}
    assert done["evidence_check"]["detail"]["best"] == 0.87 and done["evidence_check"]["detail"]["min"] == 0.60
    assert done["output_validate"]["detail"]["checks"] == [
        {"name": "citation", "ok": True}, {"name": "known_source", "ok": True},
        {"name": "numbers_grounded", "ok": True}, {"name": "numbers_in_digits", "ok": True}]
    rag = {e["step"]: e for e in events if e["graph"] == "rag" and e["state"] == "done"}
    assert rag["groq_generate"]["detail"] == {"model": "fake:heavy", "input_tokens": 100, "output_tokens": 20,
                                              "tokens": None}
    assert rag["answer_prompt"]["detail"]["sources"] == 1
    assert all(isinstance(e["ms"], int) for e in events if e["state"] == "done" and e["step"] != "run_end")


@pytest.mark.asyncio
async def test_no_question_answer_or_chunk_text_is_ever_sent(events):
    pipe, _, _, _ = make()
    result = await pipe.run(person("employee"), QUESTION)
    text = json.dumps(events)
    for secret in (QUESTION, "hotel limit", result["answer"], CHUNK["content"], "6,500", "t@company.com"):
        assert secret not in text


@pytest.mark.asyncio
async def test_a_cache_hit_takes_the_short_path(events):
    pipe, _, _, _ = make()
    await pipe.run(person("employee"), QUESTION)
    events.clear()
    await pipe.run(person("employee"), QUESTION)
    assert steps_of(events, "chat") == ["input_guard", "classify", "contextualize", "cache_lookup",
                                        "cache_validate", "respond", "run_end"]
    assert steps_of(events, "rag") == []


@pytest.mark.asyncio
async def test_a_made_up_number_shows_the_failed_check(events):
    pipe, _, _, _ = make(llm=FakeLLM(answer="The limit is Rs 9,999 per night [S1]."))
    await pipe.run(person("employee"), QUESTION)
    check = next(e for e in events if e["graph"] == "rag" and e["step"] == "output_validate"
                 and e["state"] == "done")
    assert check["result"] == "NO_EVIDENCE"
    assert check["detail"]["checks"][-1] == {"name": "numbers_grounded", "ok": False}
    assert "9,999" not in json.dumps(events)


@pytest.mark.asyncio
async def test_weak_evidence_stops_at_the_gate(events):
    pipe, _, _, _ = make(knowledge=FakeKnowledge(chunks=[dict(CHUNK, similarity=0.40)]))
    await pipe.run(person("employee"), QUESTION)
    gate = next(e for e in events if e["graph"] == "rag" and e["step"] == "evidence_check" and e["state"] == "done")
    assert gate["detail"]["best"] == 0.4 and gate["detail"]["pass"] is False
    assert "generate" not in steps_of(events, "chat")


@pytest.mark.asyncio
async def test_off_sends_nothing():
    pipeline_events.reset()
    set_request_id("run-off")
    pipe, _, _, _ = make()
    assert (await pipe.run(person("employee"), QUESTION))["status"] == "ANSWERED"
    assert not monitor.enabled()
    set_request_id("-")


@pytest.mark.asyncio
async def test_a_broken_monitor_never_breaks_the_answer(events, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("monitor bug")
    monkeypatch.setattr(monitor, "step_detail", boom)
    pipe, _, _, _ = make()
    assert (await pipe.run(person("employee"), QUESTION))["status"] == "ANSWERED"


def test_output_checks_list_only_the_checks_that_ran():
    assert monitor.output_checks("NO_CITATION") == [{"name": "citation", "ok": False}]
    assert monitor.output_checks("UNKNOWN_SOURCE") == [{"name": "citation", "ok": True},
                                                       {"name": "known_source", "ok": False}]
    assert len(monitor.output_checks(None)) == 4
    assert monitor.output_checks("NUMBER_IN_WORDS")[-1] == {"name": "numbers_in_digits", "ok": False}


# ---------------------------------------------------------------- per-viewer filter
RRF_EVENT = {"graph": "rag", "step": "rrf_fusion", "detail": {"rows": [
    {"title": "Travel policy", "section": "Hotels", "rrf": 0.0328, "access_roles": ["employee"]},
    {"title": "Board pay", "section": "Bonus", "rrf": 0.0161, "access_roles": ["finance_admin"]},
    {"title": "No roles given", "section": "x", "rrf": 0.01},
]}}
FACTS_EVENT = {"graph": "context", "step": "facts_json", "detail": {"size": 90, "cap": 2800, "facts": {
    "ticket": "RT0000001", "recommended": {"vendor_code": "V0001", "amount_excl_gst": "150000.00"},
    "other_quotes": [{"vendor_code": "V0002"}]}}}


def test_titles_only_for_documents_the_viewer_may_read():
    rows = monitor.for_viewer(RRF_EVENT, {"data_admin", "employee"})["detail"]["rows"]
    assert rows[0] == {"title": "Travel policy", "section": "Hotels", "rrf": 0.0328}
    assert rows[1] == {"title": "Document (no access)", "section": None, "rrf": 0.0161}
    assert rows[2]["title"] == "Document (no access)"                         # deny by default
    assert "access_roles" not in json.dumps(monitor.for_viewer(RRF_EVENT, {"finance_admin"}))
    assert RRF_EVENT["detail"]["rows"][0]["access_roles"] == ["employee"]     # the original is not changed


def test_facts_values_only_for_finance_admins_and_agents():
    assert monitor.for_viewer(FACTS_EVENT, {"finance_admin"})["detail"] == FACTS_EVENT["detail"]
    assert monitor.for_viewer(FACTS_EVENT, {"finance_support_agent"})["detail"] == FACTS_EVENT["detail"]
    hidden = monitor.for_viewer(FACTS_EVENT, {"data_admin"})["detail"]
    assert hidden["size"] == 90 and hidden["cap"] == 2800
    assert hidden["facts"] == {"ticket": "•••", "recommended": {"vendor_code": "•••", "amount_excl_gst": "•••"},
                               "other_quotes": [{"vendor_code": "•••"}]}


def test_graph_shape_comes_from_the_compiled_graph():
    shape = monitor.graph_shape(wiring.pipeline.graph)
    ids = {n["id"] for n in shape["nodes"]}
    assert ids == set(monitor.NODE_TYPES)
    edges = {(e["source"], e["target"]) for e in shape["edges"]}
    assert ("cache_lookup", "retrieve") in edges and ("classify", "purchase") in edges
    assert ("output_validate", "cache_store") in edges
    assert next(n for n in shape["nodes"] if n["id"] == "purchase")["type"] == "lc"


# ---------------------------------------------------------------- endpoints
def viewer(*roles):
    return UserPrincipal(uuid.uuid4(), "v@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "tok")


@pytest.fixture
def monitor_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "pipeline_view_enabled", True)
    yield
    app.dependency_overrides.clear()


def as_user(*roles) -> TestClient:
    app.dependency_overrides[auth.current_user] = lambda: viewer(*roles)
    return TestClient(app)


def test_endpoints_are_404_while_off_even_without_a_token(monkeypatch):
    monkeypatch.setattr(get_settings(), "pipeline_view_enabled", False)
    client = TestClient(app)
    assert client.get("/admin/pipeline/graph").status_code == 404
    assert client.get("/admin/pipeline/stream").status_code == 404


def test_endpoints_need_a_token_and_a_monitor_role(monitor_on):
    assert TestClient(app).get("/admin/pipeline/graph").status_code == 401
    for role in ("employee", "auditor", "knowledge_admin", "procurement", "partner"):
        assert as_user(role).get("/admin/pipeline/graph").status_code == 403, role
        assert as_user(role).get("/admin/pipeline/stream").status_code == 403, role
    for role in ("finance_admin", "data_admin", "finance_support_agent"):
        r = as_user(role).get("/admin/pipeline/graph")
        assert r.status_code == 200 and r.json()["min_score"] == 0.60, role
        assert r.json()["can_see_facts"] is (role != "data_admin")


class FakeSubscription:
    def __init__(self, events):
        self.events, self.closed = list(events), False

    async def next_event(self, timeout):
        if not self.events:
            raise ConnectionError("end of the fake channel")
        return self.events.pop(0)

    async def close(self):
        self.closed = True


def read_events(body: str) -> list[dict]:
    return [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:")]


def test_the_stream_forwards_filtered_events_and_closes(monitor_on, monkeypatch):
    sub = FakeSubscription([RRF_EVENT, FACTS_EVENT])

    async def fake_open(url):
        return sub
    monkeypatch.setattr(api, "open_subscription", fake_open)
    r = as_user("data_admin").get("/admin/pipeline/stream")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    sent = read_events(r.text)
    assert sent[0] == {"type": "ready", "can_see_facts": False}
    assert sent[1]["type"] == "step" and sent[1]["detail"]["rows"][1]["title"] == "Document (no access)"
    assert sent[2]["detail"]["facts"]["ticket"] == "•••"
    assert sent[-1]["type"] == "error"                      # Redis gone: the page reconnects
    assert sub.closed and api._open == 0


def test_an_expired_token_ends_the_stream(monitor_on, monkeypatch):
    async def fake_open(url):
        return FakeSubscription([RRF_EVENT])
    monkeypatch.setattr(api, "open_subscription", fake_open)
    monkeypatch.setattr(api, "token_expiry", lambda token: 0)
    sent = read_events(as_user("finance_admin").get("/admin/pipeline/stream").text)
    assert [e["type"] for e in sent] == ["ready", "expired"]


def test_redis_down_is_503_and_too_many_streams_is_429(monitor_on, monkeypatch):
    async def down(url):
        raise ConnectionError("no redis")
    monkeypatch.setattr(api, "open_subscription", down)
    assert as_user("finance_admin").get("/admin/pipeline/stream").status_code == 503
    monkeypatch.setattr(api, "_open", get_settings().pipeline_stream_max)
    assert as_user("finance_admin").get("/admin/pipeline/stream").status_code == 429
