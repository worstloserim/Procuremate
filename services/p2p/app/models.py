"""P2P foundation tables (schema created by migrations/versions/p0001). No business tables yet."""
import uuid
from datetime import datetime

from sqlalchemy import TIMESTAMP, BigInteger, ForeignKey, Identity, Integer, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _now():
    return mapped_column(TIMESTAMP(timezone=True), server_default=text("now()"))


class Setting(Base):
    """Client-changeable settings (section 14). Empty for now; .env values are used until a row exists."""
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = _now()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class OutboxEvent(Base):
    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True,
                                                server_default=text("gen_random_uuid()"))
    event_type: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = _now()
    sent_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class DecisionTrace(Base):
    """Context graph (section 10): one important decision, who made it and why."""
    __tablename__ = "decision_traces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True,
                                          server_default=text("gen_random_uuid()"))
    created_at: Mapped[datetime] = _now()
    kind: Mapped[str] = mapped_column(Text)               # estimate_shown, quote_finalised, partner_decision ...
    trigger: Mapped[str] = mapped_column(Text)            # what started it
    context: Mapped[dict] = mapped_column(JSONB)          # what was considered
    proposal: Mapped[dict] = mapped_column(JSONB)         # what the bot / tool proposed
    resolution: Mapped[dict] = mapped_column(JSONB)       # what was decided
    outcome: Mapped[dict | None] = mapped_column(JSONB)   # filled later (e.g. delivered on time?)
    decided_by: Mapped[str] = mapped_column(Text)         # user id, or "bot"
    decided_by_type: Mapped[str] = mapped_column(Text)    # person | bot
    request_id: Mapped[str | None] = mapped_column(Text)


class TraceLink(Base):
    __tablename__ = "trace_links"

    trace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"),
                                                primary_key=True)
    entity_type: Mapped[str] = mapped_column(Text, primary_key=True)   # ticket | vendor | item | project
    entity_id: Mapped[str] = mapped_column(Text, primary_key=True)
