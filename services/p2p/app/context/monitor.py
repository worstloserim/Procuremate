"""P5 pipeline monitor (demo only; DESIGN.md section 11 "Pipeline monitor"): the context layer of "Explain".

Events go to the shared publisher (ff_observability.pipeline_events) as graph "context". Codes only: ticket numbers,
vendor codes, item codes, project codes and decision kinds from trace_links. Never decided_by (a person's id), never
an amount outside the masked facts JSON, never vendor text. Off = nothing is sent and context_graph() reads nothing.
Only the P2P API explains (POST /tickets/{RT}/rfq/explain), so the P2P worker does not start the publisher.
"""
import logging
import time
from collections import Counter

from ff_observability import pipeline_events as events
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context import builder as CONTEXT
from app.models import DecisionTrace, Ticket, TraceLink

log = logging.getLogger("p2p.pipeline_monitor")
MAX_CODES = 10


def enabled() -> bool:
    return events.is_enabled()


def emit(step: str, state: str, **kwargs) -> None:
    events.emit("context", step, state, **kwargs)


def ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def context_graph(session: AsyncSession, ticket: Ticket, recommended_code: str | None) -> None:
    """The context graph around the ticket: the RT family and what its decision traces link to (read only, inside a
    savepoint so a failure can never spoil the explain transaction)."""
    if not enabled():
        return
    try:
        started = time.perf_counter()
        async with session.begin_nested():
            numbers = await CONTEXT._family(session, ticket)
            family_ms = ms_since(started)
            started = time.perf_counter()
            traces = select(TraceLink.trace_id).where(TraceLink.entity_type == "ticket",
                                                      TraceLink.entity_id.in_(numbers))
            links = (await session.execute(select(TraceLink.entity_type, TraceLink.entity_id)
                                           .where(TraceLink.trace_id.in_(traces)))).all()
            kinds = (await session.scalars(select(DecisionTrace.kind).where(DecisionTrace.id.in_(traces)))).all()
            links_ms = ms_since(started)
        found: dict[str, set] = {}
        for entity_type, entity_id in links:
            found.setdefault(entity_type, set()).add(entity_id)
        emit("ticket", "done", ms=family_ms, result="continue",
             detail={"code": ticket.ticket_number, "codes": sorted(numbers)[:MAX_CODES]})
        vendors = sorted(found.get("vendor", set()))
        linked = (   # read together from trace_links, so they are shown as one parallel step from the ticket
            ("vendor", {"code": recommended_code, "codes": vendors[:MAX_CODES], "count": len(vendors)}),
            ("item", {"codes": sorted(found.get("item", set()))[:MAX_CODES]}),
            ("project", {"codes": sorted(found.get("project", set()))[:MAX_CODES]}),
            ("decisions", {"count": len(kinds), "kinds": [{"name": k, "count": n}
                                                         for k, n in sorted(Counter(kinds).items())]}),
        )
        for step, _ in linked:
            emit(step, "running")
        for step, detail in linked:
            emit(step, "done", ms=links_ms, result="continue", detail=detail)
    except Exception as error:
        log.debug("pipeline_monitor_skipped", extra={"error_type": type(error).__name__})
