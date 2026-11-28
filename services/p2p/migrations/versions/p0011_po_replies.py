"""Purchase order part 2 and open items (docs/P2P_DESIGN.md section 4 stage 8, "When the item is not in the
catalogue", sections 6, 7; Batch P2.5, owner decisions 28 Nov).

  po_replies        one row per vendor reply to a PO email ("PO/... / RT..."): the delivery date read from it
                    (status reading | confirmed | later | no_date | needs_review; source model | agent).
  purchase_orders   vendor_delivery_date, delivery_date_status (waiting | confirmed | later | needs_review),
                    date_confirmed_at, date_set_by. "Deliver by" itself never changes (the penalty counts from it).
  reminders         po_id; kinds po_vendor_reminder (24 h), po_agent_alert (48 h), po_reply_read, fresh_rfq.
  selections        statuses superseded (a fresh RFQ replaced it, kept) and awaiting_approval (a sourcing quote waits
                    for the requester's confirmation and the partner); superseded_by.
  rfqs              purpose: quotes | fresh_quotes (the chosen quote expired before the PO) | sourcing (the one vendor
                    procurement found).
  sourcing          status quote_requested (the vendor procurement found was asked for a formal quote).

Inserts (Q7, Q10; same approach as p0009 A6):
  - one due fresh_rfq timer per open ticket whose selection is on hold with quote_expired (the worker starts RFQ
    round 2 with its outbox events);
  - PO timers for open POs without a delivery date, counted from now (old demo POs do not all fire at once).

Upgrade only. Nothing is deleted (rule 11).

Revision ID: p0011
Revises: p0010
Create Date: 2026-11-28
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0011"
down_revision: Union[str, Sequence[str], None] = "p0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KINDS = ("'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry',"
         "'rfq_vendor_reminder','rfq_agent_check','quote_read','rfq_finalise_due','quote_validity',"
         "'po_vendor_reminder','po_agent_alert','po_reply_read','fresh_rfq'")
SELECTION_STATUSES = ("'no_usable_quote','recommended','on_hold_budget','awaiting_reapproval','ready_for_po',"
                      "'po_on_hold','po_raised','closed','superseded','awaiting_approval'")
SOURCING_STATUSES = "'open','quote_requested','vendor_found','confirmed','not_available','cancelled','expired'"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE purchase_orders
          ADD COLUMN vendor_delivery_date  date,
          ADD COLUMN delivery_date_status  text NOT NULL DEFAULT 'waiting'
                     CHECK (delivery_date_status IN ('waiting','confirmed','later','needs_review')),
          ADD COLUMN date_confirmed_at     timestamptz,
          ADD COLUMN date_set_by           text
        """
    )
    op.execute(
        """
        CREATE TABLE po_replies (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          po_id           uuid NOT NULL REFERENCES purchase_orders(id),
          email_id        uuid NOT NULL UNIQUE REFERENCES email_messages(id),
          status          text NOT NULL DEFAULT 'reading'
                          CHECK (status IN ('reading','confirmed','later','no_date','needs_review')),
          vendor_date     date,
          date_source     text CHECK (date_source IN ('model','agent')),
          reason          text,                       -- why there is no date, or the agent's reason
          flags           jsonb NOT NULL DEFAULT '{}',
          model           text,
          read_attempts   int NOT NULL DEFAULT 0,
          read_at         timestamptz,
          vendor_asked_at timestamptz,                -- the one "please give the date" email for this reply
          created_at      timestamptz NOT NULL DEFAULT now(),
          CHECK (status NOT IN ('confirmed','later') OR vendor_date IS NOT NULL)
        )
        """
    )
    op.execute("CREATE INDEX ix_po_replies_po ON po_replies (po_id)")
    # an inbound email is a reply to an RFQ (rfq_vendor_id, P2.2) or, now, to a PO (kind po_reply)
    op.execute("ALTER TABLE email_messages DROP CONSTRAINT email_messages_inbound_check")
    op.execute("ALTER TABLE email_messages ADD CONSTRAINT email_messages_inbound_check "
               "CHECK (direction = 'out' OR (status = 'received' AND (rfq_vendor_id IS NOT NULL OR kind = 'po_reply')))")

    op.execute("ALTER TABLE reminders ADD COLUMN po_id uuid REFERENCES purchase_orders(id)")
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")

    op.execute("ALTER TABLE selections ADD COLUMN superseded_by uuid REFERENCES selections(id)")
    op.execute("ALTER TABLE selections DROP CONSTRAINT selections_status_check")
    op.execute(f"ALTER TABLE selections ADD CONSTRAINT selections_status_check "
               f"CHECK (status IN ({SELECTION_STATUSES}))")

    op.execute("ALTER TABLE rfqs ADD COLUMN purpose text NOT NULL DEFAULT 'quotes' "
               "CHECK (purpose IN ('quotes','fresh_quotes','sourcing'))")

    op.execute("ALTER TABLE sourcing DROP CONSTRAINT sourcing_status_check")
    op.execute(f"ALTER TABLE sourcing ADD CONSTRAINT sourcing_status_check CHECK (status IN ({SOURCING_STATUSES}))")

    # Q7: tickets already on hold because the chosen quote expired get RFQ round 2 from the worker
    op.execute(
        """
        INSERT INTO reminders (kind, ticket_id, rfq_id, seq, due_at)
        SELECT 'fresh_rfq', s.ticket_id, s.rfq_id, 1, now()
          FROM selections s JOIN tickets t ON t.id = s.ticket_id
         WHERE s.status = 'po_on_hold' AND s.po_hold_reason = 'quote_expired'
           AND t.status NOT IN ('closed','cancelled')
        """
    )
    # Q10: open POs without a date get the 24 h / 48 h timers, counted from now
    for kind, hours in (("po_vendor_reminder", 24), ("po_agent_alert", 48)):
        op.execute(
            f"""
            INSERT INTO reminders (kind, ticket_id, po_id, seq, due_at)
            SELECT '{kind}', p.ticket_id, p.id, 1, now() + interval '{hours} hours'
              FROM purchase_orders p JOIN tickets t ON t.id = p.ticket_id
             WHERE p.delivery_date_status = 'waiting' AND t.status NOT IN ('closed','cancelled')
            """
        )


def downgrade() -> None:
    raise RuntimeError("p0011 is upgrade only (owner decision): purchase order replies are financial records.")
