"""Human Support endpoints (design: Service LLD Human Support > Endpoints)."""
import hmac
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from ff_auth import UserPrincipal
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import handoffs
from app.core.auth import auth
from app.db import get_session
from app.models import HandoffRequest
from app.settings import get_settings

router = APIRouter(prefix="/handoffs", tags=["handoffs"])
AGENT = "finance_support_agent"
agent_only = auth.require_role(AGENT)


class RecentMessage(BaseModel):
    role: str = Field(max_length=20)
    content: str = Field(max_length=4000)


class CreateHandoff(BaseModel):
    request_id: uuid.UUID
    conversation_id: uuid.UUID
    question: str = Field(min_length=1, max_length=4000)
    chat_summary: str | None = Field(default=None, max_length=8000)
    recent_messages: list[RecentMessage] = Field(default_factory=list, max_length=6)
    reason: Literal["insufficient_evidence", "validation_failed", "llm_unavailable",
                    "knowledge_unavailable", "user_requested"]


class ReplyBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def chat_service_only(x_service_key: str | None = Header(default=None)) -> None:
    """Only the Chat service creates requests (design). It sends the shared key with the employee's token."""
    expected = get_settings().internal_service_key.get_secret_value()
    if not x_service_key or not hmac.compare_digest(x_service_key, expected):
        raise HTTPException(403, "Only the Chat service can create support requests.")


def _minutes_since(when: datetime) -> int:
    return int((datetime.now(timezone.utc) - when).total_seconds() // 60)


def _for_agent(h: HandoffRequest) -> dict:
    """What the agent sees: question, summary, last messages. Never the whole chat (design)."""
    return {
        "handoff_id": str(h.id), "status": h.status, "reason": h.reason, "question": h.question,
        "chat_summary": h.chat_summary, "recent_messages": h.recent_messages,
        "created_at": h.created_at.isoformat(), "waiting_minutes": _minutes_since(h.created_at),
        "claim_expires_at": h.claim_expires_at.isoformat() if h.claim_expires_at else None,
    }


async def _commit(session: AsyncSession, call):
    try:
        result = await call
    except handoffs.HandoffError as error:
        await session.rollback()
        raise HTTPException(error.status, error.message) from error
    await session.commit()
    return result


@router.post("", status_code=201, dependencies=[Depends(chat_service_only)])
async def create_handoff(
    body: CreateHandoff,
    response: Response,
    user: UserPrincipal = Depends(auth.current_user),   # the employee; user id comes from the token, not the body
    session: AsyncSession = Depends(get_session),
) -> dict:
    handoff, created = await _commit(session, handoffs.create(
        session, request_id=body.request_id, conversation_id=body.conversation_id, user_id=user.user_id,
        question=body.question, chat_summary=body.chat_summary,
        recent_messages=[m.model_dump() for m in body.recent_messages], reason=body.reason,
    ))
    if not created:
        response.status_code = 200
    return {"handoff_id": str(handoff.id), "status": handoff.status, "created": created}


@router.get("/queue")
async def queue(agent: UserPrincipal = Depends(agent_only), session: AsyncSession = Depends(get_session)) -> dict:
    items = await _commit(session, handoffs.open_queue(session))
    return {"count": len(items), "items": [
        {"handoff_id": str(h.id), "reason": h.reason, "question": h.question[:200],
         "created_at": h.created_at.isoformat(), "waiting_minutes": _minutes_since(h.created_at)}
        for h in items
    ]}


@router.get("/mine")
async def mine(agent: UserPrincipal = Depends(agent_only), session: AsyncSession = Depends(get_session)) -> dict:
    return {"items": [_for_agent(h) for h in await _commit(session, handoffs.my_claims(session, agent.user_id))]}


@router.post("/claim")
async def claim(agent: UserPrincipal = Depends(agent_only), session: AsyncSession = Depends(get_session)):
    handoff = await _commit(session, handoffs.claim_next(session, agent.user_id, get_settings().claim_lease_minutes))
    if handoff is None:
        return Response(status_code=204)   # queue empty
    return _for_agent(handoff)


@router.post("/{handoff_id}/renew")
async def renew(handoff_id: uuid.UUID, agent: UserPrincipal = Depends(agent_only),
                session: AsyncSession = Depends(get_session)) -> dict:
    h = await _commit(session, handoffs.renew(session, handoff_id, agent.user_id, get_settings().claim_lease_minutes))
    return _for_agent(h)


@router.post("/{handoff_id}/release")
async def release(handoff_id: uuid.UUID, agent: UserPrincipal = Depends(agent_only),
                  session: AsyncSession = Depends(get_session)) -> dict:
    h = await _commit(session, handoffs.release(session, handoff_id, agent.user_id))
    return {"handoff_id": str(h.id), "status": h.status}


@router.post("/{handoff_id}/reply")
async def reply(handoff_id: uuid.UUID, body: ReplyBody, agent: UserPrincipal = Depends(agent_only),
                session: AsyncSession = Depends(get_session)) -> dict:
    h = await _commit(session, handoffs.reply(session, handoff_id, agent.user_id, body.text.strip()))
    return {"handoff_id": str(h.id), "status": h.status}


@router.post("/{handoff_id}/cancel")
async def cancel(handoff_id: uuid.UUID, user: UserPrincipal = Depends(auth.current_user),
                 session: AsyncSession = Depends(get_session)) -> dict:
    h = await _commit(session, handoffs.cancel(session, handoff_id, user.user_id))
    return {"handoff_id": str(h.id), "status": h.status}


@router.get("/{handoff_id}")
async def get_handoff(handoff_id: uuid.UUID, user: UserPrincipal = Depends(auth.current_user),
                      session: AsyncSession = Depends(get_session)) -> dict:
    """Agent: full view. Employee: only their own request, status and the reply."""
    h = await session.get(HandoffRequest, handoff_id)
    is_agent = user.has_any_role(AGENT)
    if h is None or (not is_agent and h.user_id != user.user_id):
        raise HTTPException(404, "Request not found.")
    reply_text, _ = await handoffs.reply_text(session, h.id)
    result = {"handoff_id": str(h.id), "status": h.status, "reply": reply_text,
              "resolved_at": h.resolved_at.isoformat() if h.resolved_at else None}
    return {**_for_agent(h), **result} if is_agent else result
