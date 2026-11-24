"""Event 'publish' karna = outbox tokri mein daalna (usi transaction mein).

RabbitMQ pe bhejna relay ka kaam hai (baad mein, ff_events ke saath).
Payload mein sirf IDs, ginti aur nateeje. Kabhi password, token ya email nahi.
"""
from ff_observability.request_id import get_request_id
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OutboxEvent


def publish(session: AsyncSession, event_type: str, **payload: str | None) -> None:
    request_id = get_request_id()
    session.add(
        OutboxEvent(
            event_type=event_type,
            payload=payload,
            request_id=None if request_id == "-" else request_id,
        )
    )
    