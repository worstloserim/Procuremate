"""Publish = write to the outbox in the same transaction. A relay sends to RabbitMQ later."""
from ff_observability.request_id import get_request_id
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OutboxEvent


def publish(session: AsyncSession, event_type: str, **payload: str) -> None:
    request_id = get_request_id()
    session.add(
        OutboxEvent(
            event_type=event_type,
            payload=payload,
            request_id=None if request_id == "-" else request_id,
        )
    )
