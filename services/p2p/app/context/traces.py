"""record_trace(): save one decision trace and its links in the CALLER's transaction.

Use it next to publish() and commit once, so the action, its outbox event and its trace
are saved together or not at all (section 10):

    trace = await record_trace(session, kind="estimate_shown", trigger="chat_request", ...,
                               links=[("ticket", "RT0000001"), ("item", "ITM-42")])
    publish(session, "p2p.estimate_shown", trace_id=str(trace.id), ...)
    await session.commit()
"""
from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.events.publisher import current_request_id
from app.models import DecisionTrace, TraceLink

ENTITY_TYPES = ("ticket", "vendor", "item", "project")
DECIDER_TYPES = ("person", "bot")


async def record_trace(
    session: AsyncSession,
    *,
    kind: str,
    trigger: str,
    context: dict,
    proposal: dict,
    resolution: dict,
    decided_by: str,
    decided_by_type: str,
    links: Iterable[tuple[str, str]] = (),
) -> DecisionTrace:
    if decided_by_type not in DECIDER_TYPES:
        raise ValueError(f"decided_by_type must be one of {DECIDER_TYPES}")
    links = list(links)
    for entity_type, _ in links:
        if entity_type not in ENTITY_TYPES:
            raise ValueError(f"entity_type must be one of {ENTITY_TYPES}")

    trace = DecisionTrace(kind=kind, trigger=trigger, context=context, proposal=proposal,
                          resolution=resolution, decided_by=decided_by, decided_by_type=decided_by_type,
                          request_id=current_request_id())
    session.add(trace)
    await session.flush()   # gives trace.id; nothing is committed here
    session.add_all(TraceLink(trace_id=trace.id, entity_type=t, entity_id=str(i)) for t, i in links)
    return trace
