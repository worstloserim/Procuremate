import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.context.traces import record_trace
from app.events.publisher import publish
from app.models import DecisionTrace, OutboxEvent, TraceLink
from app.settings import get_settings


async def _trace(session, **overrides):
    kwargs = dict(kind="estimate_shown", trigger="chat_request", context={"prices": [80000, 82000]},
                  proposal={"estimate_inr": 81000}, resolution={"shown": True}, decided_by="bot",
                  decided_by_type="bot", links=[("ticket", "RT0000001"), ("item", "ITM-1"), ("project", "P-10")])
    kwargs.update(overrides)
    return await record_trace(session, **kwargs)


@pytest.mark.asyncio
async def test_trace_links_and_outbox_in_one_transaction(session):
    trace = await _trace(session)
    publish(session, "p2p.estimate_shown", trace_id=str(trace.id), ticket="RT0000001")
    await session.flush()

    saved = await session.get(DecisionTrace, trace.id)
    assert saved.outcome is None and saved.decided_by_type == "bot"
    links = (await session.execute(select(TraceLink.entity_type, TraceLink.entity_id)
                                   .where(TraceLink.trace_id == trace.id))).all()
    assert sorted(links) == [("item", "ITM-1"), ("project", "P-10"), ("ticket", "RT0000001")]
    event = (await session.execute(select(OutboxEvent)
                                   .where(OutboxEvent.payload["trace_id"].astext == str(trace.id)))).scalar_one()
    assert event.event_type == "p2p.estimate_shown" and event.sent_at is None


@pytest.mark.asyncio
async def test_rollback_removes_trace_and_event_together():
    engine = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as s:
            trace = await _trace(s)
            publish(s, "p2p.test_rollback", trace_id=str(trace.id))
            await s.flush()
            await s.rollback()
        async with AsyncSession(engine) as s:
            traces = await s.scalar(select(func.count()).select_from(DecisionTrace).where(DecisionTrace.id == trace.id))
            events = await s.scalar(select(func.count()).select_from(OutboxEvent)
                                    .where(OutboxEvent.payload["trace_id"].astext == str(trace.id)))
        assert (traces, events) == (0, 0)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_python_checks_reject_bad_values(session):
    with pytest.raises(ValueError):
        await _trace(session, decided_by_type="robot")
    with pytest.raises(ValueError):
        await _trace(session, links=[("invoice", "INV-1")])


@pytest.mark.asyncio
async def test_database_checks_reject_bad_values(session):
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            await session.execute(text(
                "INSERT INTO decision_traces (kind, trigger, decided_by, decided_by_type) "
                "VALUES ('x', 'y', 'bot', 'robot')"))
    trace = await _trace(session, links=[])
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            await session.execute(text(
                "INSERT INTO trace_links VALUES (:id, 'invoice', 'INV-1')"), {"id": trace.id})
