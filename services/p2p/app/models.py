"""P2P tables. Schema is created by the raw-SQL migrations (p0001 foundation, p0002 master data)."""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import TIMESTAMP, BigInteger, ForeignKey, Identity, Integer, Numeric, Text, text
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


# ---------------------------------------------------------------- master data (section 3, p0002)
# User ids are Identity ids, stored without a foreign key (rule 1). Nothing is deleted (rule 11).

def _uuid_pk():
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))


class _Changed:
    """created_at, updated_at, updated_by on every master data table."""
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class Project(_Changed, Base):
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = _uuid_pk()
    project_code: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    partner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))   # owner (Identity id)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | closed


class Task(_Changed, Base):
    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"))
    task_code: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | closed


class Budget(_Changed, Base):
    """One row per project. available = amount - spent - committed (never stored)."""
    __tablename__ = "budgets"

    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"),
                                                  primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), server_default=text("0"))
    spent: Mapped[Decimal] = mapped_column(Numeric(14, 2), server_default=text("0"))
    committed: Mapped[Decimal] = mapped_column(Numeric(14, 2), server_default=text("0"))


class Item(_Changed, Base):
    __tablename__ = "items"

    id: Mapped[uuid.UUID] = _uuid_pk()
    item_code: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(Text, server_default=text("'each'"))
    category: Mapped[str | None] = mapped_column(Text)
    item_type: Mapped[str] = mapped_column(Text)                                 # goods | repair_service
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | inactive


class Vendor(_Changed, Base):
    """No bank columns: bank details stay in the secure finance system (sections 3, 12)."""
    __tablename__ = "vendors"

    id: Mapped[uuid.UUID] = _uuid_pk()
    vendor_code: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    contact_person: Mapped[str | None] = mapped_column(Text)
    quote_email: Mapped[str | None] = mapped_column(Text)
    accounts_email: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    gstin: Mapped[str | None] = mapped_column(Text)        # unique when given (partial index)
    pan: Mapped[str | None] = mapped_column(Text)          # not unique
    address: Mapped[str | None] = mapped_column(Text)
    payment_terms_days: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | inactive
    rating: Mapped[Decimal | None] = mapped_column(Numeric(2, 1))               # filled at stage 12


class VendorItem(_Changed, Base):
    __tablename__ = "vendor_items"

    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("items.id"), primary_key=True)
    latest_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    warranty: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | inactive
    price_updated_at: Mapped[datetime] = _now()
