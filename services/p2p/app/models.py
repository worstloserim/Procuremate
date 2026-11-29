"""P2P tables. Schema is created by the raw-SQL migrations (p0001 foundation, p0002 and p0003 master data,
p0004 requests and tickets, p0005 partner approval, reminders and email messages, p0006 sourcing, p0007 RFQ,
p0008 vendor quotes, p0009 finalise, p0010 purchase orders, p0011 PO replies and fresh RFQs, p0012 delivery and
invoice, p0013 three-way match, FT and EX tickets, confirmation rounds, p0014 payments, adjustments, vendor
ratings)."""
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Date, ForeignKey, Identity, Integer, Numeric, Text, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _now():
    return mapped_column(TIMESTAMP(timezone=True), server_default=text("now()"))


class Setting(Base):
    """Client-changeable settings (section 14). .env values are used until a row exists.
    P1.3c rows: 'company' (legal name, GSTIN, addresses, PO number format) and 'mailbox' (section 3)."""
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


# ---------------------------------------------------------------- master data part 2 (section 3, p0003)
class PenaltyTerms(_Changed, Base):
    """Delivery and penalty terms printed on every PO. vendor_id NULL = company default; a vendor row overrides
    it. Both percentages are % of the value excl. GST: since P4.1 (owner decision D1, 29 Nov) the invoice's
    taxable value at payment (never more than the PO value)."""
    __tablename__ = "penalty_terms"

    id: Mapped[uuid.UUID] = _uuid_pk()
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    penalty_pct_per_day: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    max_penalty_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    grace_days: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | inactive


class FinanceAgent(_Changed, Base):
    """A finance support agent for P2P ticket assignment (section 5). Identity id only (rule 1)."""
    __tablename__ = "finance_agents"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | away
    p2p_skill: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


# ---------------------------------------------------------------- requests and tickets (sections 4, 5; p0004)
class Requisition(Base):
    """One purchase request, stages 1 to 4. status: draft -> codes_ok (or on_hold_budget) -> submitted."""
    __tablename__ = "requisitions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    request_id: Mapped[str] = mapped_column(Text, unique=True)       # Chat's request id (rule 12)
    requester_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    manager_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    partner_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))   # approver = project owner
    project_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"))
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id"))
    need_by: Mapped[date] = mapped_column(Date)
    delivery_location: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'draft'"))
    no_vendor: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    estimate_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    estimate_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    estimate_basis: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    estimate_trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True),
                                                                ForeignKey("decision_traces.id"))
    self_approval: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    source: Mapped[str] = mapped_column(Text, server_default=text("'catalogue'"))   # catalogue | non_catalogue
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class RequisitionLine(Base):
    __tablename__ = "requisition_lines"

    id: Mapped[uuid.UUID] = _uuid_pk()
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requisitions.id"))
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("items.id"))  # None: P1.7
    item_name: Mapped[str | None] = mapped_column(Text)          # the requester's words (not in the catalogue)
    specification: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    line_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))


class Ticket(Base):
    """RT ticket (requester's) or PT ticket (procurement). Statuses: app/tools/ticket.py STATUSES."""
    __tablename__ = "tickets"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_number: Mapped[str] = mapped_column(Text, unique=True)
    ticket_type: Mapped[str] = mapped_column(Text)                    # rt | procurement | finance_tracking | exception
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requisitions.id"))
    requester_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(Text)
    assigned_agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    assigned_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))


class TicketLink(Base):
    __tablename__ = "ticket_links"

    parent_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"),
                                                        primary_key=True)
    child_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"),
                                                       primary_key=True)
    link_type: Mapped[str] = mapped_column(Text)                      # procurement | finance_tracking | exception
    created_at: Mapped[datetime] = _now()


class TicketNote(Base):
    """work = internal, never emailed; customer = shown to the requester and emailed (email_status)."""
    __tablename__ = "ticket_notes"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    note_type: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    author_id: Mapped[str] = mapped_column(Text)
    author_type: Mapped[str] = mapped_column(Text)                    # person | bot
    on_behalf_of: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    email_status: Mapped[str | None] = mapped_column(Text)            # customer notes: queued | sent | failed
    created_at: Mapped[datetime] = _now()


class TicketStatusHistory(Base):
    __tablename__ = "ticket_status_history"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    old_status: Mapped[str | None] = mapped_column(Text)
    new_status: Mapped[str] = mapped_column(Text)
    changed_by: Mapped[str] = mapped_column(Text)
    changed_by_type: Mapped[str] = mapped_column(Text)
    on_behalf_of: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- partner approval (section 4 stage 5; p0005)
class PartnerApproval(Base):
    """One approval request to the project owner. status: pending -> approved | rejected | expired."""
    __tablename__ = "partner_approvals"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    round: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requisitions.id"))
    partner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    requester_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    requester_name: Mapped[str | None] = mapped_column(Text)
    self_approval: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    amount_basis: Mapped[str] = mapped_column(Text, server_default=text("'estimate'"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    channel: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    exception_reason: Mapped[str | None] = mapped_column(Text)
    exception_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"))
    sent_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))


class Reminder(Base):
    """A due timer for the P2P worker (section 7). Never deleted: done or cancelled."""
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    kind: Mapped[str] = mapped_column(Text)   # approval_* | sourcing_check | confirm_* | rfq_* (P2.1)
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("partner_approvals.id"))
    sourcing_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sourcing.id"))
    rfq_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("rfqs.id"))   # P2.1
    email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"))  # P2.2
    po_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))   # P2.5
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"))   # P3.1
    seq: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    due_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default=text("'due'"))   # due | done | cancelled
    done_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = _now()


class Sourcing(Base):
    """An item that is not in the catalogue, sourced by procurement (P1.7). status: open -> vendor_found ->
    confirmed (sent for partner approval) | not_available | cancelled | expired (cost not confirmed in 3 days)."""
    __tablename__ = "sourcing"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"), unique=True)
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requisitions.id"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    wait_until: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    last_update_at: Mapped[datetime] = _now()
    last_check_at: Mapped[datetime] = _now()
    agent_alerted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("items.id"))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    found_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    found_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    confirm_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"))
    created_at: Mapped[datetime] = _now()
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))


class EmailMessage(Base):
    """Every P2P email. The simulator writes it in the caller's transaction (owner decision Q3, 25 Nov)."""
    __tablename__ = "email_messages"

    id: Mapped[uuid.UUID] = _uuid_pk()
    message_id: Mapped[str] = mapped_column(Text, unique=True)
    direction: Mapped[str] = mapped_column(Text, server_default=text("'out'"))
    mail_mode: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    from_address: Mapped[str | None] = mapped_column(Text)
    to_addresses: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    cc_addresses: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    to_user_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(UUID(as_uuid=True)), server_default=text("'{}'"))
    cc_user_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(UUID(as_uuid=True)), server_default=text("'{}'"))
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'queued'"))   # queued | sent | failed | received
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))   # P2.1
    # P2.2: an inbound vendor reply (direction 'in') is linked to its RFQ vendor row and the RFQ email it answers
    rfq_vendor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("rfq_vendors.id"))
    in_reply_to: Mapped[str | None] = mapped_column(Text)
    received_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))   # who added it in the simulator
    flags: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    created_at: Mapped[datetime] = _now()
    sent_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    # P3.2 (p0013): the agent dismissed an invoice email with a wrong reference, with a reason
    dismissed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    dismissed_by: Mapped[str | None] = mapped_column(Text)
    dismiss_reason: Mapped[str | None] = mapped_column(Text)


class EmailAttachment(Base):
    """A PDF attached to a vendor reply (P2.2). stored = False: bank details were found, so the file is not kept,
    only its hash and the masked text (owner decision A2, 27 Nov)."""
    __tablename__ = "email_attachments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    email_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"))
    file_name: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(Text)
    pages: Mapped[int | None] = mapped_column(Integer)
    extracted_text: Mapped[str | None] = mapped_column(Text)
    problem: Mapped[str | None] = mapped_column(Text)   # encrypted | too_many_pages | unreadable | no_text
    stored: Mapped[bool] = mapped_column(Boolean)
    storage_key: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- RFQ (section 4 stage 6; p0007, P2.1)
class Rfq(Base):
    """One request for quotation per RT ticket and round. status: open -> closed (later batches)."""
    __tablename__ = "rfqs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requisitions.id"))
    round: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    sent_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    due_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    vendors_mapped: Mapped[int] = mapped_column(Integer)
    vendors_asked: Mapped[int] = mapped_column(Integer)
    min_quotes: Mapped[int] = mapped_column(Integer)
    first_quote_noted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))   # P2.2
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))              # P2.3
    purpose: Mapped[str] = mapped_column(Text, server_default=text("'quotes'"))   # P2.5: quotes|fresh_quotes|sourcing
    created_at: Mapped[datetime] = _now()


class RfqVendor(Base):
    """One vendor of an RFQ. status: sent | replied | no_reply | declined | not_sent (reason no_quote_email)."""
    __tablename__ = "rfq_vendors"

    id: Mapped[uuid.UUID] = _uuid_pk()
    rfq_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("rfqs.id"))
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    message_id: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    replied_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- quotes (section 4 stage 6; p0008, P2.2)
class Quote(Base):
    """One vendor reply read as a quote. status: reading -> complete | incomplete | declined | needs_review.
    A later reply from the same vendor supersedes it (is_current False); it stays for history."""
    __tablename__ = "quotes"

    id: Mapped[uuid.UUID] = _uuid_pk()
    rfq_vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("rfq_vendors.id"))
    email_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"), unique=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'reading'"))
    is_current: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("quotes.id"))
    superseded_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    flags: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    read_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    model: Mapped[str | None] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    missing_asked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    completed_by: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class Selection(Base):
    """Stage 7 (p0009, P2.3): the bot's recommendation and the agent's choice for one RFQ.
    status: no_usable_quote | recommended | on_hold_budget | awaiting_reapproval | ready_for_po | closed."""
    __tablename__ = "selections"

    id: Mapped[uuid.UUID] = _uuid_pk()
    rfq_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("rfqs.id"), unique=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    status: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(Text)                # all_answered | go_ahead | timer_48h
    recommended_quote_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("quotes.id"))
    rule: Mapped[str | None] = mapped_column(Text)
    meets_need_by: Mapped[bool | None] = mapped_column(Boolean)
    inputs: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'"))
    recommended_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    recommend_trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"))
    chosen_quote_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("quotes.id"))
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    amount_excl_gst: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    amount_incl_gst: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    increase_pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 2))
    chosen_by: Mapped[str | None] = mapped_column(Text)
    chosen_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    finalise_trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"))
    reapproval_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("partner_approvals.id"))
    quote_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    po_hold_reason: Mapped[str | None] = mapped_column(Text)     # P2.4: why the PO waits (status po_on_hold)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("selections.id"))  # P2.5
    explanation: Mapped[dict | None] = mapped_column(JSONB)      # C4 (p0016): advice only, never the decision
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- purchase order (section 4 stage 8; p0010, P2.4)
class PoCounter(Base):
    """The gapless PO counter: one row per printed prefix ('PO/2026-27/'), locked in the PO's transaction."""
    __tablename__ = "po_counters"

    prefix: Mapped[str] = mapped_column(Text, primary_key=True)
    last_seq: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = _now()


class PurchaseOrder(Base):
    """One PO per RT ticket. company / vendor / delivery_address / penalty_* are COPIES taken when it was raised."""
    __tablename__ = "purchase_orders"

    id: Mapped[uuid.UUID] = _uuid_pk()
    po_number: Mapped[str] = mapped_column(Text, unique=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"), unique=True)
    selection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("selections.id"), unique=True)
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requisitions.id"))
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"))
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    quote_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("quotes.id"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'sent'"))
    po_date: Mapped[date] = mapped_column(Date)
    amount_excl_gst: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    gst_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    total_incl_gst: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    quote_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    delivery_days: Mapped[int] = mapped_column(Integer)
    deliver_by: Mapped[date] = mapped_column(Date)
    requested_by: Mapped[date] = mapped_column(Date)
    payment_terms: Mapped[str] = mapped_column(Text)
    penalty_pct_per_day: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    max_penalty_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    grace_days: Mapped[int] = mapped_column(Integer)
    penalty_source: Mapped[str] = mapped_column(Text)              # vendor | default
    company: Mapped[dict] = mapped_column(JSONB)
    vendor: Mapped[dict] = mapped_column(JSONB)
    delivery_address: Mapped[str] = mapped_column(Text)
    pdf_storage_key: Mapped[str] = mapped_column(Text)
    pdf_sha256: Mapped[str] = mapped_column(Text)
    pdf_size_bytes: Mapped[int] = mapped_column(Integer)
    email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"))
    raised_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    # P2.5 (p0011): the vendor's delivery date. deliver_by never changes (the penalty counts from it).
    vendor_delivery_date: Mapped[date | None] = mapped_column(Date)
    delivery_date_status: Mapped[str] = mapped_column(Text, server_default=text("'waiting'"))
    date_confirmed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    date_set_by: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, server_default=text("0"))   # C3 (p0015): 0 = never amended


class PoReply(Base):
    """One vendor reply to a PO email (P2.5). status: reading | confirmed | later | no_date | needs_review."""
    __tablename__ = "po_replies"

    id: Mapped[uuid.UUID] = _uuid_pk()
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    email_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"), unique=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'reading'"))
    vendor_date: Mapped[date | None] = mapped_column(Date)
    date_source: Mapped[str | None] = mapped_column(Text)        # model | agent
    reason: Mapped[str | None] = mapped_column(Text)
    flags: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    model: Mapped[str | None] = mapped_column(Text)
    read_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    read_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    vendor_asked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = _now()


class PoVersion(Base):
    """C3 (p0015): one row per PO version (Rev 0 = the original, written at the first amendment). The PO row and its
    lines always hold the current version; these rows are the history. Insert only."""
    __tablename__ = "po_versions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    revision: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(Text, unique=True)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    changes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    reason: Mapped[str | None] = mapped_column(Text)
    pdf_storage_key: Mapped[str] = mapped_column(Text)
    pdf_sha256: Mapped[str] = mapped_column(Text)
    pdf_size_bytes: Mapped[int] = mapped_column(Integer)
    email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"))
    amended_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class PoLine(Base):
    __tablename__ = "po_lines"

    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"), primary_key=True)
    line_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("items.id"))
    item_code: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit: Mapped[str] = mapped_column(Text)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    gst_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    amount_excl_gst: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    gst_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    total_incl_gst: Mapped[Decimal] = mapped_column(Numeric(14, 2))


class QuoteField(Base):
    """One value of a quote: where it came from (model | agent | default) and the plain-code check
    (ok | needs_review | missing)."""
    __tablename__ = "quote_fields"

    quote_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("quotes.id"), primary_key=True)
    field: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    check_status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    set_by: Mapped[str] = mapped_column(Text)
    set_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- delivery and invoice (stage 9; p0012, P3.1)
class Invoice(Base):
    """One saved vendor invoice. A duplicate (same vendor + normalised number) is never saved (unique index).
    status complete | needs_review. checks: {field: {source, check, reason}}."""
    __tablename__ = "invoices"

    id: Mapped[uuid.UUID] = _uuid_pk()
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    email_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"), unique=True)
    status: Mapped[str] = mapped_column(Text)
    invoice_number: Mapped[str | None] = mapped_column(Text)
    invoice_number_norm: Mapped[str | None] = mapped_column(Text)
    invoice_date: Mapped[date | None] = mapped_column(Date)
    vendor_gstin: Mapped[str | None] = mapped_column(Text)
    po_number_on_invoice: Mapped[str | None] = mapped_column(Text)
    delivered_date: Mapped[date | None] = mapped_column(Date)
    taxable_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    gst_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    grand_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    payment_days: Mapped[int | None] = mapped_column(Integer)
    due_date: Mapped[date | None] = mapped_column(Date)
    checks: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    flags: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    model: Mapped[str | None] = mapped_column(Text)
    starts_confirmation: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    reviewed_by: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    # P3.2 (p0013): status superseded (a corrected invoice replaced it) | set_aside (agent, with a reason)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"))
    set_aside_by: Mapped[str | None] = mapped_column(Text)
    set_aside_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    set_aside_reason: Mapped[str | None] = mapped_column(Text)


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"

    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"), primary_key=True)
    line_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    gst_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    checks: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))


class DeliveryConfirmation(Base):
    """The requester's answer (one per ticket and round, P3.2), or the agent's record of it on their behalf."""
    __tablename__ = "delivery_confirmations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    round: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"))
    outcome: Mapped[str] = mapped_column(Text)        # received_ok | damaged | wrong_item | short_quantity
    received_date: Mapped[date] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[str] = mapped_column(Text)
    recorded_by_type: Mapped[str] = mapped_column(Text)   # requester | agent
    recorded_by_name: Mapped[str | None] = mapped_column(Text)
    on_behalf_of: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    on_behalf_of_name: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class DeliveryLine(Base):
    __tablename__ = "delivery_lines"

    confirmation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("delivery_confirmations.id"),
                                                       primary_key=True)
    line_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    quantity_ordered: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    quantity_received: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    condition: Mapped[str] = mapped_column(Text)      # ok | damaged | wrong_item | short


# ---------------------------------------------------------------- three-way match (stage 10; p0013, P3.2)
class DeliveryRound(Base):
    """A confirmation round: 1 = the first invoice; n+1 = a replacement or the rest of a short delivery."""
    __tablename__ = "delivery_rounds"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    round: Mapped[int] = mapped_column(Integer)
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"))
    started_by: Mapped[str] = mapped_column(Text)              # vendor_email | agent
    started_by_user: Mapped[str | None] = mapped_column(Text)
    email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("email_messages.id"))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class MatchResult(Base):
    """One run of the three-way match (never deleted). differences: [{line_no, field, po, invoice, received}]."""
    __tablename__ = "match_results"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"))
    confirmation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("delivery_confirmations.id"))
    round: Mapped[int] = mapped_column(Integer)
    passed: Mapped[bool] = mapped_column(Boolean)
    differences: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'"))
    tolerance_inr: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    basis: Mapped[str] = mapped_column(Text)                    # po_qty | received_qty
    trigger: Mapped[str] = mapped_column(Text)
    ex_ticket_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    created_at: Mapped[datetime] = _now()


class ExceptionCase(Base):
    """One EX ticket: kind mismatch | short | return, status open | resolved (match_passed | agent_resolved)."""
    __tablename__ = "exceptions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ex_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"), unique=True)
    ft_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    rt_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    first_match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("match_results.id"))
    last_match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("match_results.id"))
    vendor_emailed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    returned_on: Mapped[date | None] = mapped_column(Date)
    return_note: Mapped[str | None] = mapped_column(Text)
    rest_expected: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    undelivered_closed_qty: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    undelivered_reason: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- payment and close (stages 11, 12; p0014, P4.1)
class Payment(Base):
    """One payment the agent recorded after paying in the bank or ERP (the bot never pays). The amounts are copies
    of the payable at that moment and never change; status recorded -> reversed is the only change (once).
    No bank account number anywhere (section 12): only the UTR / payment reference."""
    __tablename__ = "payments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    ft_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    rt_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("purchase_orders.id"))
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("invoices.id"))
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"))
    request_id: Mapped[str] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'recorded'"))   # recorded | reversed
    paid_on: Mapped[date] = mapped_column(Date)
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    utr: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    gross: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    taxable: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    days_late: Mapped[int] = mapped_column(Integer)
    penalty_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    penalty_cap_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    penalty_calculated: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    penalty_waived: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    penalty_deducted: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    deductions_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    net_payable: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    match_passed: Mapped[bool] = mapped_column(Boolean)
    amount_differs: Mapped[bool] = mapped_column(Boolean)
    difference_reason: Mapped[str | None] = mapped_column(Text)
    committed_released: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    spent_added: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    recorded_by: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime] = _now()
    trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"))
    reversed_by: Mapped[str | None] = mapped_column(Text)
    reversed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    reversal_reason: Mapped[str | None] = mapped_column(Text)


class PaymentAdjustment(Base):
    """penalty_waiver | deduction (amount, reason) | reversal (payment_id, reason). Never deleted; a waiver or
    deduction added by mistake is withdrawn (with a reason) before the payment."""
    __tablename__ = "payment_adjustments"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ft_ticket_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    kind: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    reason: Mapped[str] = mapped_column(Text)
    payment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("payments.id"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))   # active | withdrawn
    withdrawn_by: Mapped[str | None] = mapped_column(Text)
    withdrawn_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    withdrawn_reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("decision_traces.id"))


class VendorRating(Base):
    """Insert only: one row per change of a vendor's rating (vendors.rating holds the current value)."""
    __tablename__ = "vendor_ratings"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("vendors.id"))
    rating: Mapped[Decimal | None] = mapped_column(Numeric(2, 1))
    previous_rating: Mapped[Decimal | None] = mapped_column(Numeric(2, 1))
    orders: Mapped[int] = mapped_column(Integer)
    on_time: Mapped[int] = mapped_column(Integer)
    first_pass: Mapped[int] = mapped_column(Integer)
    exceptions: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    ft_ticket_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tickets.id"))
    payment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("payments.id"))
    created_at: Mapped[datetime] = _now()
