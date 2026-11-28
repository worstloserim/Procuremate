"""Delivery and invoice, stage 9 (docs/P2P_DESIGN.md section 4 stage 9, sections 6, 7, 12, 13; Batch P3.1, owner
decisions 28 Nov).

  invoices                one per vendor invoice that was read and saved. A duplicate (same vendor, same invoice
                          number after normalising) is NEVER saved: the partial UNIQUE index (vendor_id,
                          invoice_number_norm) makes the database refuse it even when two arrive at the same time.
                          status complete | needs_review. checks = per header field {source, check, reason}.
                          starts_confirmation = the first saved invoice of the PO (it started the requester's
                          confirmation; a second invoice does not).
  invoice_lines           the invoice's lines (item, quantity, unit price excl. GST, GST %), each with its check.
  delivery_confirmations  the requester's answer, one per ticket: received_ok | damaged | wrong_item |
                          short_quantity. recorded_by_type agent = recorded for the requester with a reason.
  delivery_lines          per PO line: quantity ordered and received, condition.
  reminders               invoice_id; kinds invoice_read, delivery_reminder (days 1-3), delivery_agent_alert (day 4).
  email_messages          an inbound email may now be a delivery_invoice too (linked to the PO by its reference, or
                          saved unlinked for the agent when the reference is unknown).

No data is inserted: old POs simply have no invoice yet. Upgrade only. Nothing is deleted (rule 11).

Revision ID: p0012
Revises: p0011
Create Date: 2026-11-28
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0012"
down_revision: Union[str, Sequence[str], None] = "p0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KINDS = ("'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry',"
         "'rfq_vendor_reminder','rfq_agent_check','quote_read','rfq_finalise_due','quote_validity',"
         "'po_vendor_reminder','po_agent_alert','po_reply_read','fresh_rfq',"
         "'invoice_read','delivery_reminder','delivery_agent_alert'")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE invoices (
          id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          po_id                 uuid NOT NULL REFERENCES purchase_orders(id),
          ticket_id             uuid NOT NULL REFERENCES tickets(id),
          vendor_id             uuid NOT NULL REFERENCES vendors(id),
          email_id              uuid NOT NULL UNIQUE REFERENCES email_messages(id),
          status                text NOT NULL CHECK (status IN ('complete','needs_review')),
          invoice_number        text,
          invoice_number_norm   text,                 -- upper case, no spaces, '-', '/', '_' or '.'
          invoice_date          date,
          vendor_gstin          text,
          po_number_on_invoice  text,
          delivered_date        date,
          taxable_total         numeric(14,2),
          gst_total             numeric(14,2),
          grand_total           numeric(14,2),
          payment_days          int CHECK (payment_days IS NULL OR payment_days BETWEEN 0 AND 365),
          due_date              date,                 -- invoice date + the PO payment terms
          checks                jsonb NOT NULL DEFAULT '{}',
          flags                 jsonb NOT NULL DEFAULT '{}',
          model                 text,
          starts_confirmation   boolean NOT NULL DEFAULT false,
          reviewed_by           text,
          reviewed_at           timestamptz,
          review_note           text,
          created_at            timestamptz NOT NULL DEFAULT now(),
          updated_at            timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX ux_invoices_vendor_number ON invoices (vendor_id, invoice_number_norm) "
               "WHERE invoice_number_norm IS NOT NULL")
    op.execute("CREATE INDEX ix_invoices_po ON invoices (po_id)")
    op.execute("CREATE INDEX ix_invoices_ticket ON invoices (ticket_id)")
    op.execute(
        """
        CREATE TABLE invoice_lines (
          invoice_id    uuid NOT NULL REFERENCES invoices(id),
          line_no       int NOT NULL CHECK (line_no BETWEEN 1 AND 50),
          description   text,
          quantity      numeric(12,3),
          unit_price    numeric(14,2),               -- excluding GST
          gst_percent   numeric(5,2),
          checks        jsonb NOT NULL DEFAULT '{}',  -- per value {source, check, reason}
          PRIMARY KEY (invoice_id, line_no)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE delivery_confirmations (
          id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_id          uuid NOT NULL UNIQUE REFERENCES tickets(id),
          po_id              uuid NOT NULL REFERENCES purchase_orders(id),
          invoice_id         uuid REFERENCES invoices(id),
          outcome            text NOT NULL
                             CHECK (outcome IN ('received_ok','damaged','wrong_item','short_quantity')),
          received_date      date NOT NULL,
          description        text,
          recorded_by        text NOT NULL,           -- the requester's or the agent's user id
          recorded_by_type   text NOT NULL CHECK (recorded_by_type IN ('requester','agent')),
          recorded_by_name   text,                    -- work name, for "recorded by X on behalf of Y"
          on_behalf_of       uuid NOT NULL,           -- always the requester
          on_behalf_of_name  text,
          reason             text,                    -- the agent's reason, e.g. "confirmed by phone"
          created_at         timestamptz NOT NULL DEFAULT now(),
          CHECK (outcome = 'received_ok' OR description IS NOT NULL),
          CHECK (recorded_by_type = 'requester' OR reason IS NOT NULL)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE delivery_lines (
          confirmation_id    uuid NOT NULL REFERENCES delivery_confirmations(id),
          line_no            int NOT NULL,            -- the PO line
          quantity_ordered   numeric(12,3) NOT NULL,
          quantity_received  numeric(12,3) NOT NULL CHECK (quantity_received >= 0),
          condition          text NOT NULL CHECK (condition IN ('ok','damaged','wrong_item','short')),
          PRIMARY KEY (confirmation_id, line_no)
        )
        """
    )

    op.execute("ALTER TABLE reminders ADD COLUMN invoice_id uuid REFERENCES invoices(id)")
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")

    op.execute("ALTER TABLE email_messages DROP CONSTRAINT email_messages_inbound_check")
    op.execute("ALTER TABLE email_messages ADD CONSTRAINT email_messages_inbound_check "
               "CHECK (direction = 'out' OR (status = 'received' AND "
               "(rfq_vendor_id IS NOT NULL OR kind IN ('po_reply','delivery_invoice'))))")


def downgrade() -> None:
    raise RuntimeError("p0012 is upgrade only (owner decision): invoices and delivery confirmations are financial "
                       "records.")
