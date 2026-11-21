"""Handoff queue rules (design: Service LLD Human Support). The API calls these; tests call them directly."""
import logging
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.events.publisher import publish
from app.models import HandoffEvent, HandoffRequest

log = logging.getLogger("human_support.handoffs")


class HandoffError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _event(session: AsyncSession, handoff_id, event_type: str, actor_id=None, body: str | None = None) -> None:
    session.add(HandoffEvent(handoff_id=handoff_id, event_type=event_type, actor_id=actor_id, body=body))
    log.info("handoff_event", extra={"event": event_type, "handoff_id": str(handoff_id)})  # -> ff_handoff_events_total


async def return_expired_claims(session: AsyncSession) -> int:
    """An idle claim (lease over) goes back to the queue. Runs before every queue read and claim."""
    rows = (await session.execute(text(
        """
        UPDATE handoff_requests
        SET status = 'open', claimed_by = NULL, claim_expires_at = NULL, claimed_at = NULL
        WHERE status = 'claimed' AND claim_expires_at < now()
        RETURNING id
        """
    ))).scalars().all()
    for handoff_id in rows:
        _event(session, handoff_id, "lease_expired")
    return len(rows)


async def create(
    session: AsyncSession, *, request_id: uuid.UUID, conversation_id: uuid.UUID, user_id: uuid.UUID,
    question: str, chat_summary: str | None, recent_messages: list[dict], reason: str,
) -> tuple[HandoffRequest, bool]:
    """One request per request_id: calling again returns the same one (design: idempotent)."""
    existing = await session.scalar(select(HandoffRequest).where(HandoffRequest.request_id == request_id))
    if existing is not None:
        return existing, False
    handoff = HandoffRequest(
        request_id=request_id, conversation_id=conversation_id, user_id=user_id, question=question,
        chat_summary=chat_summary, recent_messages=recent_messages[-6:], reason=reason,
    )
    session.add(handoff)
    await session.flush()
    _event(session, handoff.id, "created", user_id)
    publish(session, "handoff.requested", handoff_id=str(handoff.id), conversation_id=str(conversation_id),
            request_id=str(request_id), reason=reason)
    return handoff, True


async def open_queue(session: AsyncSession, limit: int = 50) -> list[HandoffRequest]:
    await return_expired_claims(session)
    return list((await session.scalars(
        select(HandoffRequest).where(HandoffRequest.status == "open")
        .order_by(HandoffRequest.created_at).limit(limit)
    )).all())


async def claim_next(session: AsyncSession, agent_id: uuid.UUID, lease_minutes: int) -> HandoffRequest | None:
    """Oldest open request. One statement + SKIP LOCKED: two agents never get the same one."""
    await return_expired_claims(session)
    handoff_id = (await session.execute(text(
        """
        UPDATE handoff_requests
        SET status = 'claimed', claimed_by = :agent_id,
            claimed_at = now(), claim_expires_at = now() + make_interval(mins => :lease)
        WHERE id = (
            SELECT id FROM handoff_requests
            WHERE status = 'open'
            ORDER BY created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        RETURNING id
        """
    ), {"agent_id": agent_id, "lease": lease_minutes})).scalar()
    if handoff_id is None:
        return None
    _event(session, handoff_id, "claimed", agent_id)
    handoff = await session.get(HandoffRequest, handoff_id, populate_existing=True)
    publish(session, "handoff.claimed", handoff_id=str(handoff_id), conversation_id=str(handoff.conversation_id))
    return handoff


async def my_claims(session: AsyncSession, agent_id: uuid.UUID) -> list[HandoffRequest]:
    await return_expired_claims(session)
    return list((await session.scalars(
        select(HandoffRequest).where(HandoffRequest.status == "claimed", HandoffRequest.claimed_by == agent_id)
        .order_by(HandoffRequest.claimed_at)
    )).all())


async def _held_by(session: AsyncSession, handoff_id: uuid.UUID, agent_id: uuid.UUID) -> HandoffRequest:
    await return_expired_claims(session)
    handoff = await session.get(HandoffRequest, handoff_id, populate_existing=True)
    if handoff is None:
        raise HandoffError(404, "not_found", "Request not found.")
    if handoff.status != "claimed" or handoff.claimed_by != agent_id:
        raise HandoffError(409, "not_your_claim", "You do not hold this request (it was released or expired).")
    return handoff


async def renew(session: AsyncSession, handoff_id: uuid.UUID, agent_id: uuid.UUID, lease_minutes: int):
    handoff = await _held_by(session, handoff_id, agent_id)
    await session.execute(text(
        "UPDATE handoff_requests SET claim_expires_at = now() + make_interval(mins => :lease) WHERE id = :id"
    ), {"lease": lease_minutes, "id": handoff_id})
    _event(session, handoff_id, "renewed", agent_id)
    await session.refresh(handoff)
    return handoff


async def release(session: AsyncSession, handoff_id: uuid.UUID, agent_id: uuid.UUID) -> HandoffRequest:
    handoff = await _held_by(session, handoff_id, agent_id)
    handoff.status, handoff.claimed_by, handoff.claim_expires_at, handoff.claimed_at = "open", None, None, None
    _event(session, handoff_id, "released", agent_id)
    return handoff


async def reply(session: AsyncSession, handoff_id: uuid.UUID, agent_id: uuid.UUID, body: str) -> HandoffRequest:
    handoff = await _held_by(session, handoff_id, agent_id)
    handoff.status, handoff.claim_expires_at = "resolved", None
    handoff.resolved_at = (await session.execute(text("SELECT now()"))).scalar()
    _event(session, handoff_id, "replied", agent_id, body)
    # outbox in the same transaction: a reply is never lost (design). Chat gets it from here.
    publish(session, "handoff.resolved", handoff_id=str(handoff_id), conversation_id=str(handoff.conversation_id),
            request_id=str(handoff.request_id), reply=body)
    return handoff


async def cancel(session: AsyncSession, handoff_id: uuid.UUID, user_id: uuid.UUID) -> HandoffRequest:
    handoff = await session.get(HandoffRequest, handoff_id)
    if handoff is None or handoff.user_id != user_id:
        raise HandoffError(404, "not_found", "Request not found.")
    if handoff.status not in ("open", "claimed"):
        raise HandoffError(409, "already_closed", f"The request is already {handoff.status}.")
    handoff.status, handoff.claimed_by, handoff.claim_expires_at = "cancelled", None, None
    _event(session, handoff_id, "cancelled", user_id)
    publish(session, "handoff.cancelled", handoff_id=str(handoff_id), conversation_id=str(handoff.conversation_id))
    return handoff


async def reply_text(session: AsyncSession, handoff_id: uuid.UUID) -> tuple[str | None, uuid.UUID | None]:
    event = await session.scalar(
        select(HandoffEvent).where(HandoffEvent.handoff_id == handoff_id, HandoffEvent.event_type == "replied")
        .order_by(HandoffEvent.created_at.desc()).limit(1)
    )
    return (event.body, event.actor_id) if event else (None, None)
