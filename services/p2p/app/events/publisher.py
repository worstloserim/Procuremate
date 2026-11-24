"""Publish = write to the outbox in the same transaction as the change (audit trail, section 13).
A relay sends unsent rows to RabbitMQ later. This function never commits."""
from ff_observability.request_id import get_request_id
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OutboxEvent


def current_request_id() -> str | None:
    request_id = get_request_id()
    return None if request_id == "-" else request_id


def publish(session: AsyncSession, event_type: str, **payload) -> OutboxEvent:
    event = OutboxEvent(event_type=event_type, payload=payload, request_id=current_request_id())
    session.add(event)
    return event
