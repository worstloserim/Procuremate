"""Purchase order, stage 8 part 1 (docs/P2P_DESIGN.md sections 3, 4 stage 8, 11, 13; Batch P2.4, owner decisions
28 Nov).

  purchase_orders  one PO per RT ticket (UNIQUE ticket_id and selection_id: raising again returns the same PO,
                   rule 12). It keeps a COPY of the company details, the vendor, the delivery address and the
                   penalty terms, so later edits in Data admin never change an old PO (CLAUDE.md open item).
                   status: sent (later batches: confirmed, delivered, closed).
  po_lines         the item lines of a PO (one line today).
  po_counters      the gapless PO counter: one row per printed prefix (the PO number with {SEQ:n} left out, e.g.
                   'PO/2026-27/'), locked FOR UPDATE in the PO's transaction. A rollback undoes the +1, so numbers
                   have no gaps; with {FY} in the format the count restarts on 1 April.
  selections       new statuses po_raised and po_on_hold (+ po_hold_reason); 'closed' is allowed without a chosen
                   quote (the all-vendors-declined case of P2.3a). Old rows are not changed.

Upgrade only (owner decision): downgrade stops with a message. Nothing is deleted (rule 11).

Revision ID: p0010
Revises: p0009
Create Date: 2026-11-28
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0010"
down_revision: Union[str, Sequence[str], None] = "p0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ("'no_usable_quote','recommended','on_hold_budget','awaiting_reapproval','ready_for_po','po_on_hold',"
            "'po_raised','closed'")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE po_counters (
          prefix      text PRIMARY KEY,                -- the PO number without its sequence, e.g. 'PO/2026-27/'
          last_seq    int NOT NULL CHECK (last_seq >= 0),
          updated_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE purchase_orders (
          id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          po_number            text NOT NULL UNIQUE,
          ticket_id            uuid NOT NULL UNIQUE REFERENCES tickets(id),
          selection_id         uuid NOT NULL UNIQUE REFERENCES selections(id),
          requisition_id       uuid NOT NULL REFERENCES requisitions(id),
          project_id           uuid NOT NULL REFERENCES projects(id),
          vendor_id            uuid NOT NULL REFERENCES vendors(id),
          quote_id             uuid NOT NULL REFERENCES quotes(id),
          status               text NOT NULL DEFAULT 'sent' CHECK (status IN ('sent')),
          po_date              date NOT NULL,                  -- India date (IST) of the PO
          amount_excl_gst      numeric(14,2) NOT NULL CHECK (amount_excl_gst > 0),   -- committed to the budget
          gst_amount           numeric(14,2) NOT NULL CHECK (gst_amount >= 0),
          total_incl_gst       numeric(14,2) NOT NULL,
          quote_total          numeric(14,2),                  -- the vendor's own total, kept for comparison
          delivery_days        int NOT NULL CHECK (delivery_days >= 0),
          deliver_by           date NOT NULL,                  -- Q2: PO date + quoted delivery days
          requested_by         date NOT NULL,                  -- the need-by date, printed for information
          payment_terms        text NOT NULL,
          penalty_pct_per_day  numeric(5,2) NOT NULL,
          max_penalty_pct      numeric(5,2) NOT NULL,
          grace_days           int NOT NULL,
          penalty_source       text NOT NULL CHECK (penalty_source IN ('vendor','default')),
          company              jsonb NOT NULL,                 -- copy: legal_name, gstin, billing_address
          vendor               jsonb NOT NULL,                 -- copy: code, name, address, gstin (no bank data)
          delivery_address     text NOT NULL,
          pdf_storage_key      text NOT NULL,
          pdf_sha256           text NOT NULL CHECK (pdf_sha256 ~ '^[0-9a-f]{64}$'),
          pdf_size_bytes       int NOT NULL CHECK (pdf_size_bytes > 0),
          email_id             uuid REFERENCES email_messages(id),
          raised_by            text NOT NULL,                  -- 'bot' or the agent who pressed Raise PO again
          created_at           timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_purchase_orders_project ON purchase_orders (project_id)")
    op.execute("CREATE INDEX ix_purchase_orders_vendor ON purchase_orders (vendor_id)")
    op.execute(
        """
        CREATE TABLE po_lines (
          po_id            uuid NOT NULL REFERENCES purchase_orders(id),
          line_no          int NOT NULL CHECK (line_no >= 1),
          item_id          uuid REFERENCES items(id),
          item_code        text,
          description      text NOT NULL,
          quantity         numeric(12,3) NOT NULL CHECK (quantity > 0),
          unit             text NOT NULL,
          unit_price       numeric(14,2) NOT NULL,           -- excl. GST
          gst_percent      numeric(5,2) NOT NULL,
          amount_excl_gst  numeric(14,2) NOT NULL,
          gst_amount       numeric(14,2) NOT NULL,
          total_incl_gst   numeric(14,2) NOT NULL,
          PRIMARY KEY (po_id, line_no)
        )
        """
    )

    # selections: two new statuses, a hold reason, and 'closed' without a chosen quote (P2.3a all declined)
    op.execute("ALTER TABLE selections ADD COLUMN po_hold_reason text")
    op.execute("ALTER TABLE selections DROP CONSTRAINT selections_status_check")
    op.execute(f"ALTER TABLE selections ADD CONSTRAINT selections_status_check CHECK (status IN ({STATUSES}))")
    op.execute("ALTER TABLE selections DROP CONSTRAINT selections_check")
    op.execute("ALTER TABLE selections ADD CONSTRAINT selections_check "
               "CHECK (status IN ('no_usable_quote','recommended','closed') OR chosen_quote_id IS NOT NULL)")
    op.execute("ALTER TABLE selections ADD CONSTRAINT selections_po_hold_check "
               "CHECK ((status = 'po_on_hold') = (po_hold_reason IS NOT NULL))")


def downgrade() -> None:
    raise RuntimeError("p0010 is upgrade only (owner decision, P2.4): purchase orders are financial records.")
