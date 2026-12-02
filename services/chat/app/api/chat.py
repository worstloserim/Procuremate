import asyncio
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import StreamingResponse
from ff_auth import UserPrincipal
from ff_observability.request_id import get_request_id
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import escalation, memory
from app.clients.support import SupportUnavailable
from app.core import wiring
from app.core.auth import auth
from app.db import SessionLocal, get_session
from app.events.publisher import publish
from app.llm import usage
from app.models import ROLE_RANK, Conversation, ConversationSummary, Message, MessageFeedback

router = APIRouter(tags=["chat"])
log = logging.getLogger("chat.api")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)  # the guard applies the 2000 limit with a clear status
    conversation_id: uuid.UUID | None = None


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=1000)


async def _own_conversation(session: AsyncSession, conversation_id: uuid.UUID, user: UserPrincipal) -> Conversation:
    conversation = await session.get(Conversation, conversation_id)
    if conversation is None or conversation.user_id != user.user_id:
        raise HTTPException(404, "Conversation not found.")  # someone else's looks the same as missing
    return conversation


def _reopen(session: AsyncSession, conversation: Conversation, user: UserPrincipal) -> None:
    conversation.status = "active"
    conversation.archived_at = None
    publish(session, "conversation.reopened", conversation_id=str(conversation.id), user_id=str(user.user_id))


async def _prepare(session: AsyncSession, body: ChatRequest, user: UserPrincipal):
    """Find or create the chat, and build the memory for the pipeline."""
    if body.conversation_id:
        conversation = await _own_conversation(session, body.conversation_id, user)
        if conversation.status == "archived":
            _reopen(session, conversation, user)  # design: an archived chat continues with its summary
    else:
        conversation = Conversation(user_id=user.user_id, title=body.message.strip()[:60] or "New chat")
        session.add(conversation)
        await session.flush()
    history, memory_text = await memory.build_memory(
        session, user.user_id, conversation.id, wiring.guard.mask_pii(body.message), wiring.embedder
    )
    p2p_step, summary = None, None
    if body.conversation_id:
        p2p_step = await memory.open_p2p_step(session, conversation.id)
        latest = await memory.latest_summary(session, conversation.id)
        summary = latest.content if latest else None   # the purchase step's context (DESIGN.md 6.7)
    return conversation, history, memory_text, p2p_step, summary


def _drafts(session: AsyncSession, user: UserPrincipal) -> memory.P2PDrafts:
    """The user's own earlier purchase steps. Lazy: only the purchase node reads them (no query otherwise)."""
    return memory.P2PDrafts(session, user.user_id, wiring.settings.p2p_draft_reuse_days)


def _next_p2p_step(result: dict) -> dict | None:
    """The purchase step to save on this answer. A blocked message keeps the open step (the employee can
    answer again); every other answer saves what the Request agent returned (None = no open step)."""
    if result.get("status") == "BLOCKED_INPUT":
        return result.get("p2p_step")
    return result.get("p2p_next")


async def _save_answer(session: AsyncSession, conversation: Conversation, user: UserPrincipal, result: dict,
                       started: float, request_id: str, memory_text: str, received_at: datetime) -> dict:
    """Save question and answer, write the events, and build the reply (same for /v1/chat and the stream).
    The question keeps the time the request arrived; the answer gets now(), so the turn order is stable."""
    latency = round((time.perf_counter() - started) * 1000)
    now = datetime.now(timezone.utc)
    offer_reason = escalation.escalation_reason(result)
    answer_text = escalation.message(offer_reason, result.get("language")) if offer_reason else result["answer"]

    session.add(Message(
        conversation_id=conversation.id, user_id=user.user_id, role="user",
        content=result.get("clean_question") or "[blocked message]",  # masked text only, never raw secrets
        request_id=request_id, created_at=received_at,
    ))
    answer = Message(
        conversation_id=conversation.id, user_id=user.user_id, role="assistant",
        content=answer_text, status=result["status"], intent=result.get("intent_label"),
        from_cache=bool(result.get("from_cache")), model=result.get("model"),
        prompt_version=wiring.settings.prompt_version,
        input_tokens=result.get("input_tokens"), output_tokens=result.get("output_tokens"),
        latency_ms=latency, citations=result.get("citations") or [], request_id=request_id,
        escalation_reason=offer_reason,
        escalation_expires_at=escalation.offer_expires(now, wiring.settings.escalation_offer_hours)
        if offer_reason else None,
        p2p_step=_next_p2p_step(result),
        created_at=max(now, received_at),   # same clock as the question, never before it
    )
    session.add(answer)
    conversation.last_message_at = now
    await session.flush()
    if offer_reason:
        log.info("escalation_offered", extra={"reason": offer_reason})
        publish(session, "question.escalation_offered", conversation_id=str(conversation.id),
                message_id=str(answer.id), reason=offer_reason)
    publish(session, "question.answered", conversation_id=str(conversation.id),
            message_id=str(answer.id), user_id=str(user.user_id),
            status=result["status"], from_cache=str(bool(result.get("from_cache"))).lower())
    await usage.add_to(session)  # llm_usage rows of this request, in the same commit as the answer
    await session.commit()

    clean, standalone = result.get("clean_question"), result.get("standalone_question")
    return {
        "conversation_id": str(conversation.id),
        "message_id": str(answer.id),
        "status": result["status"],
        "answer": answer_text,
        "citations": result.get("citations") or [],
        "escalation": _escalation_view(answer),
        "from_cache": bool(result.get("from_cache")),
        "understood_as": standalone if standalone and standalone != clean else None,
        "used_memory": bool(memory_text),
        "latency_ms": latency,
        "request_id": request_id,
        "actions": _actions(answer),
    }


def _actions(m: Message) -> list[dict]:
    """Reply buttons of an open purchase step ([{label, reply}]); clicking one sends `reply` as the next message."""
    return (m.p2p_step or {}).get("actions") or []


@router.post("/v1/chat")
async def chat(
    body: ChatRequest,
    background: BackgroundTasks,
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    started, received_at = time.perf_counter(), datetime.now(timezone.utc)
    request_id, role = get_request_id(), usage.role_group(user)
    async with usage.context(user.user_id, role, request_id):
        conversation, history, memory_text, p2p_step, summary = await _prepare(session, body, user)
        result = await wiring.pipeline.run(user, body.message, history=history, memory=memory_text,
                                           p2p_step=p2p_step, summary=summary, p2p_drafts=_drafts(session, user))
        reply = await _save_answer(session, conversation, user, result, started, request_id, memory_text,
                                   received_at)
    # after the reply is sent: a new summary every SUMMARY_EVERY_MESSAGES messages
    background.add_task(memory.summarize_if_needed, conversation.id, user.user_id, wiring.llm, wiring.embedder,
                        role=role, request_id=request_id)
    return reply


def _sse(event: dict) -> str:
    """One Server-Sent Event."""
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _pieces(text: str) -> list[str]:
    """The answer split into words (keeping spaces and line breaks), to send one by one."""
    return re.findall(r"\S+\s*|\s+", text)


@router.post("/v1/chat/stream")
async def chat_stream(body: ChatRequest, user: UserPrincipal = Depends(auth.current_user)) -> StreamingResponse:
    """Same as /v1/chat, but the answer arrives word by word (text/event-stream).

    Events: {"type":"started"} → {"type":"delta","text":"…"} … → {"type":"answer", ...full reply...}
    or {"type":"error"}. Only the CHECKED answer is streamed: the pipeline (including output_validate)
    finishes first, so an amount that is not in the sources is never shown (design: evidence gate).
    """
    request_id, role = get_request_id(), usage.role_group(user)
    after_reply = BackgroundTasks()
    delay = wiring.settings.stream_word_delay_ms / 1000

    received_at = datetime.now(timezone.utc)    # when the request arrived: the question's time

    async def events():
        started = time.perf_counter()
        try:
            async with usage.context(user.user_id, role, request_id), SessionLocal() as session:
                conversation, history, memory_text, p2p_step, summary = await _prepare(session, body, user)
                yield _sse({"type": "started", "conversation_id": str(conversation.id), "request_id": request_id})
                result = await wiring.pipeline.run(user, body.message, history=history, memory=memory_text,
                                                   p2p_step=p2p_step, summary=summary,
                                                   p2p_drafts=_drafts(session, user))
                reply = await _save_answer(session, conversation, user, result, started, request_id, memory_text,
                                           received_at)
            after_reply.add_task(memory.summarize_if_needed, conversation.id, user.user_id,
                                 wiring.llm, wiring.embedder, role=role, request_id=request_id)
            for piece in _pieces(reply["answer"]):
                yield _sse({"type": "delta", "text": piece})
                await asyncio.sleep(delay)
            yield _sse({"type": "answer", **reply})
        except HTTPException as error:
            yield _sse({"type": "error", "status": error.status_code, "message": error.detail})
        except Exception:
            log.exception("chat_stream_failed")
            yield _sse({"type": "error", "status": 500, "message": "Something went wrong. Please try again."})

    return StreamingResponse(events(), media_type="text/event-stream", background=after_reply,
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _as_uuid(request_id: str) -> uuid.UUID:
    """Our request ids are uuid hex; a caller-sent X-Request-ID may not be, so map it stably."""
    try:
        return uuid.UUID(request_id)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_URL, request_id)


def _escalation_view(m: Message) -> dict | None:
    if not m.escalation_reason:
        return None
    return {"reason": m.escalation_reason, "request_id": m.request_id,
            "expires_at": m.escalation_expires_at.isoformat() if m.escalation_expires_at else None,
            "handoff_id": str(m.handoff_id) if m.handoff_id else None, "handoff_status": m.handoff_status}


@router.post("/v1/chat/{request_id}/escalate", status_code=202)
async def escalate(
    request_id: str,
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """The employee said yes to the offer: send the question to Human Support (design step 3)."""
    offer = await session.scalar(select(Message).where(
        Message.request_id == request_id, Message.role == "assistant", Message.user_id == user.user_id))
    if offer is None or not offer.escalation_reason:
        raise HTTPException(404, "There is no support offer for this request.")
    if offer.handoff_id:                       # asked twice: same handoff (idempotent)
        return {"handoff_id": str(offer.handoff_id), "status": offer.handoff_status}
    if offer.escalation_expires_at and offer.escalation_expires_at < datetime.now(timezone.utc):
        raise HTTPException(410, "This offer has expired. Please ask the question again.")

    question = await session.scalar(select(Message.content).where(
        Message.request_id == request_id, Message.role == "user"))
    summary = await memory.latest_summary(session, offer.conversation_id)
    recent = await memory.recent_turns(session, offer.conversation_id, 6)
    mask = wiring.guard.mask_pii
    payload = {
        "request_id": str(_as_uuid(request_id)), "conversation_id": str(offer.conversation_id),
        "question": mask(question or offer.content), "chat_summary": mask(summary.content) if summary else None,
        "recent_messages": [{"role": m["role"], "content": mask(m["content"])[:4000]} for m in recent],
        "reason": offer.escalation_reason,
    }
    try:
        created = await wiring.support.create_handoff(user.token, payload)
    except SupportUnavailable as error:
        log.warning("escalation_failed", extra={"error": str(error)})
        raise HTTPException(503, "Human support is not reachable right now. Your offer stays valid; "
                                 "please try again.") from error
    offer.handoff_id, offer.handoff_status = uuid.UUID(created["handoff_id"]), created["status"]
    publish(session, "handoff.requested", conversation_id=str(offer.conversation_id),
            handoff_id=created["handoff_id"], reason=offer.escalation_reason)
    log.info("escalation_confirmed", extra={"reason": offer.escalation_reason})
    await session.commit()
    return {"handoff_id": created["handoff_id"], "status": created["status"]}


async def _deliver_human_replies(session: AsyncSession, conversation: Conversation, user: UserPrincipal) -> None:
    """Demo mode without RabbitMQ: ask Human Support about open handoffs and save any reply as a
    human_agent message (later: the handoff.resolved consumer does this)."""
    pending = (await session.scalars(select(Message).where(
        Message.conversation_id == conversation.id, Message.handoff_status.in_(("open", "claimed"))))).all()
    changed = False
    for offer in pending:
        try:
            handoff = await wiring.support.get_handoff(user.token, offer.handoff_id)
        except SupportUnavailable:
            return                              # try again on the next load
        if handoff is None or handoff["status"] == offer.handoff_status:
            continue
        offer.handoff_status, changed = handoff["status"], True
        if handoff["status"] == "resolved" and handoff.get("reply"):
            session.add(Message(conversation_id=conversation.id, user_id=user.user_id, role="human_agent",
                                content=handoff["reply"], status="HUMAN_REPLY", handoff_id=offer.handoff_id))
            conversation.last_message_at = datetime.now(timezone.utc)
            publish(session, "handoff.reply_delivered", conversation_id=str(conversation.id),
                    handoff_id=str(offer.handoff_id))
            log.info("human_reply_delivered", extra={"handoff_id": str(offer.handoff_id)})
    if changed:
        await session.commit()


@router.get("/v1/conversations")
async def list_conversations(
    status: Literal["active", "archived", "all"] = "all",
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    counts = (
        select(Message.conversation_id, func.count().label("n"))
        .group_by(Message.conversation_id).subquery()
    )
    query = (
        select(Conversation, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.user_id)
        .order_by(Conversation.last_message_at.desc())
        .limit(50)
    )
    if status != "all":
        query = query.where(Conversation.status == status)
    rows = (await session.execute(query)).all()
    return {"conversations": [
        {"conversation_id": str(c.id), "title": c.title, "status": c.status, "messages": n,
         "last_message_at": c.last_message_at.isoformat()}
        for c, n in rows
    ]}


@router.get("/v1/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: uuid.UUID,
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    conversation = await _own_conversation(session, conversation_id, user)
    await _deliver_human_replies(session, conversation, user)
    rows = (await session.execute(
        select(Message, MessageFeedback.rating)
        .outerjoin(MessageFeedback, (MessageFeedback.message_id == Message.id)
                   & (MessageFeedback.user_id == user.user_id))
        .where(Message.conversation_id == conversation_id).order_by(Message.created_at, ROLE_RANK)
    )).all()
    return {"conversation_id": str(conversation.id), "status": conversation.status, "messages": [
        {"message_id": str(m.id), "role": m.role, "content": m.content, "status": m.status,
         "citations": m.citations, "from_cache": m.from_cache, "feedback": rating,
         "request_id": m.request_id, "escalation": _escalation_view(m), "actions": _actions(m),
         "created_at": m.created_at.isoformat()}
        for m, rating in rows
    ]}


@router.get("/v1/conversations/{conversation_id}/memory")
async def conversation_memory(
    conversation_id: uuid.UUID,
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """What the assistant remembers about this chat (its summaries)."""
    await _own_conversation(session, conversation_id, user)
    rows = (await session.scalars(
        select(ConversationSummary).where(ConversationSummary.conversation_id == conversation_id)
        .order_by(ConversationSummary.created_at)
    )).all()
    return {"summaries": [
        {"covers_messages": s.message_count, "content": s.content, "created_at": s.created_at.isoformat()}
        for s in rows
    ]}


@router.post("/v1/conversations/{conversation_id}/reopen")
async def reopen_conversation(
    conversation_id: uuid.UUID,
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    conversation = await _own_conversation(session, conversation_id, user)
    if conversation.status == "archived":
        _reopen(session, conversation, user)
        await session.commit()
    return {"conversation_id": str(conversation.id), "status": conversation.status}


@router.post("/v1/messages/{message_id}/feedback")
async def give_feedback(
    message_id: uuid.UUID,
    body: FeedbackRequest,
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    message = await session.get(Message, message_id)
    if message is None or message.user_id != user.user_id or message.role != "assistant":
        raise HTTPException(404, "Message not found.")
    feedback = await session.scalar(
        select(MessageFeedback).where(MessageFeedback.message_id == message_id,
                                      MessageFeedback.user_id == user.user_id)
    )
    if feedback is None:
        feedback = MessageFeedback(message_id=message_id, user_id=user.user_id, rating=body.rating)
        session.add(feedback)
    feedback.rating, feedback.comment = body.rating, body.comment
    publish(session, "feedback.given", message_id=str(message_id), user_id=str(user.user_id),
            rating=body.rating)
    await session.commit()
    return {"message_id": str(message_id), "rating": body.rating}
