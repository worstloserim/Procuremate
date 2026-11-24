"""messages.p2p_step (c0005) on the real PostgreSQL, inside a rolled-back transaction: the open purchase step
saved on the bot's last answer is what the next message continues from."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import memory
from app.api.chat import _actions, _next_p2p_step
from app.models import Conversation, Message

STEP = {"step": "need_confirm", "request_id": "chat-1", "requisition_id": "req-1",
        "actions": [{"label": "Yes, send for approval", "reply": "Yes, send the approval request"}]}
CLOCK = datetime.now(timezone.utc)


async def _chat(session) -> Conversation:
    conversation = Conversation(user_id=uuid.uuid4(), title="Laptop")
    session.add(conversation)
    await session.flush()
    return conversation


async def _say(session, conversation, role, content, step=None) -> Message:
    """now() is the same for every row of one transaction, so each message gets its own later time."""
    global CLOCK
    CLOCK += timedelta(seconds=1)
    message = Message(conversation_id=conversation.id, user_id=conversation.user_id, role=role,
                      content=content, p2p_step=step, created_at=CLOCK)
    session.add(message)
    await session.flush()
    return message


@pytest.mark.asyncio
async def test_open_step_of_the_last_answer_is_read_back_with_its_buttons(session):
    conversation = await _chat(session)
    await _say(session, conversation, "user", "PRJ-101 T01")
    answer = await _say(session, conversation, "assistant", "Shall I send the approval request?", STEP)
    assert await memory.open_p2p_step(session, conversation.id) == STEP
    assert _actions(answer)[0]["label"] == "Yes, send for approval"


@pytest.mark.asyncio
async def test_a_later_answer_without_a_step_closes_the_dialog(session):
    conversation = await _chat(session)
    await _say(session, conversation, "assistant", "Shall I send the approval request?", STEP)
    later = await _say(session, conversation, "assistant", "The hotel limit is ... [S1]")
    assert await memory.open_p2p_step(session, conversation.id) is None
    assert _actions(later) == []


@pytest.mark.asyncio
async def test_a_new_chat_has_no_open_step(session):
    assert await memory.open_p2p_step(session, uuid.uuid4()) is None


def test_a_blocked_message_keeps_the_open_step_other_answers_save_their_own():
    assert _next_p2p_step({"status": "BLOCKED_INPUT", "p2p_step": STEP}) == STEP
    assert _next_p2p_step({"status": "ANSWERED", "p2p_step": STEP, "p2p_next": None}) is None
    assert _next_p2p_step({"status": "ANSWERED", "p2p_next": STEP}) == STEP
