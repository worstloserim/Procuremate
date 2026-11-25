"""Bug E1 through the real API on PostgreSQL (rolled back): the lead-time warning's buttons reach the /v1/chat
reply and the stored messages, and the question always comes before its answer when a chat is reloaded."""
import uuid
from datetime import date, datetime, timezone

import httpx
import pytest
import pytest_asyncio
from ff_auth import RoleGrant, UserPrincipal

from app import memory
from app.core import wiring
from app.core.auth import auth
from app.db import get_session
from app.main import app
from app.models import Conversation, Message
from app.pipeline import p2p_agent

from tests.test_purchase_flow import FakeP2P, ScriptLLM, make

START = "I need 2 laptops by this Friday"   # 27 Nov; "next Friday" = 4 Dec (owner decision, 25 Nov)
BUTTONS = ["Keep 2026-11-27", "Choose a later date", "Cancel request"]


@pytest_asyncio.fixture
async def api(session, monkeypatch):
    user = UserPrincipal(uuid.uuid4(), "ravi@company.com", None, (RoleGrant("employee", "global"),), "tok")

    async def same_session():
        yield session

    llm = ScriptLLM({START: {"item": "laptop", "quantity": "2", "need_by": "2026-11-27"}}, {START: "purchase_request"})
    monkeypatch.setattr(wiring, "pipeline", make(llm, FakeP2P()))
    monkeypatch.setattr(p2p_agent, "_today", lambda: date(2026, 11, 24))
    monkeypatch.setattr(memory, "summarize_if_needed", _no_summary)
    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[auth.current_user] = lambda: user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, user
    app.dependency_overrides.clear()


async def _no_summary(*args, **kwargs):
    return None


@pytest.mark.asyncio
async def test_the_warning_buttons_are_in_the_reply_and_in_the_reloaded_chat(api):
    client, _ = api
    r = await client.post("/v1/chat", json={"message": START})
    assert r.status_code == 200, r.text
    reply = r.json()
    assert reply["answer"].startswith("Usual delivery takes 5 to 7 days; 2026-11-27 may be too soon.")
    assert [a["label"] for a in reply["actions"]] == BUTTONS

    r = await client.get(f"/v1/conversations/{reply['conversation_id']}/messages")
    messages = r.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]          # question first, then the answer
    assert [a["label"] for a in messages[-1]["actions"]] == BUTTONS


@pytest.mark.asyncio
async def test_same_created_at_still_puts_the_question_first(api, session):
    client, user = api
    conversation = Conversation(user_id=user.user_id, title="tie")
    session.add(conversation)
    await session.flush()
    same = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
    for role, content in (("assistant", "the answer"), ("user", "the question")):   # answer inserted first
        session.add(Message(conversation_id=conversation.id, user_id=user.user_id, role=role, content=content,
                            created_at=same))
        await session.flush()

    r = await client.get(f"/v1/conversations/{conversation.id}/messages")
    assert [m["role"] for m in r.json()["messages"]] == ["user", "assistant"]
    turns = await memory.recent_turns(session, conversation.id, 6)
    assert [t["role"] for t in turns] == ["user", "assistant"]
