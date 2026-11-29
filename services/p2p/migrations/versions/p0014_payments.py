"""Payment and close (docs/P2P_DESIGN.md section 4 stages 11 and 12, sections 6, 7, 10, 13; Batch P4.1, owner
decisions 29 Nov).

  payments            one row per recorded payment. The amounts are COPIES of the payable at the moment of recording
                      (gross, penalty, waivers, deductions, net) and never change. status recorded -> reversed is the
                      only change, done once by a reversal. Partial UNIQUE (ft_ticket_id) WHERE status = 'recorded':
                      one live payment per FT. request_id UNIQUE: the same request again returns the same payment
                      (rule 12). committed_released / spent_added store the budget effect so a reversal undoes it
                      exactly. No bank account number anywhere (section 12): only the UTR / payment reference.
  payment_adjustments penalty_waiver | deduction (amount > 0, reason) and reversal (payment_id, reason). Never deleted;
                      a waiver or deduction added by mistake is marked withdrawn (with a reason) before the payment.
  vendor_ratings      insert only: one row per rating change, with the counts and the reason. vendors.rating (p0002,
                      "filled at stage 12") holds the current value.
  reminders           kinds payment_reminder (3 days before the due date) and payment_overdue (the day after the due
                      date). Both sit on the FT ticket (reminders.ticket_id), so no new column.

Upgrade only, no data inserted. Nothing is deleted (rule 11).

Revision ID: p0014
Revises: p0013
Create Date: 2026-11-29
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0014"
down_revision: Union[str, Sequence[str], None] = "p0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KINDS = ("'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry',"
         "'rfq_vendor_reminder','rfq_agent_check','quote_read','rfq_finalise_due','quote_validity',"
         "'po_vendor_reminder','po_agent_alert','po_reply_read','fresh_rfq',"
         "'invoice_read','delivery_reminder','delivery_agent_alert','match_due',"
         "'payment_reminder','payment_overdue'")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE payments (
          id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ft_ticket_id        uuid NOT NULL REFERENCES tickets(id),
          rt_ticket_id        uuid NOT NULL REFERENCES tickets(id),
          po_id               uuid NOT NULL REFERENCES purchase_orders(id),
          invoice_id          uuid NOT NULL REFERENCES invoices(id),
          vendor_id           uuid NOT NULL REFERENCES vendors(id),
          project_id          uuid NOT NULL REFERENCES projects(id),
          request_id          text NOT NULL UNIQUE,
          status              text NOT NULL DEFAULT 'recorded' CHECK (status IN ('recorded','reversed')),
          paid_on             date NOT NULL,
          amount_paid         numeric(14,2) NOT NULL CHECK (amount_paid >= 0),
          utr                 text NOT NULL CHECK (utr ~ '^[A-Za-z0-9]{6,30}$'),
          note                text,
          gross               numeric(14,2) NOT NULL,
          taxable             numeric(14,2) NOT NULL,
          days_late           int NOT NULL CHECK (days_late >= 0),
          penalty_rate        numeric(5,2) NOT NULL,
          penalty_cap_pct     numeric(5,2) NOT NULL,
          penalty_calculated  numeric(14,2) NOT NULL CHECK (penalty_calculated >= 0),
          penalty_waived      numeric(14,2) NOT NULL CHECK (penalty_waived >= 0),
          penalty_deducted    numeric(14,2) NOT NULL CHECK (penalty_deducted >= 0),
          deductions_total    numeric(14,2) NOT NULL CHECK (deductions_total >= 0),
          net_payable         numeric(14,2) NOT NULL CHECK (net_payable >= 0),
          match_passed        boolean NOT NULL,
          amount_differs      boolean NOT NULL,
          difference_reason   text,
          committed_released  numeric(14,2) NOT NULL,
          spent_added         numeric(14,2) NOT NULL,
          recorded_by         text NOT NULL,
          recorded_at         timestamptz NOT NULL DEFAULT now(),
          trace_id            uuid REFERENCES decision_traces(id),
          reversed_by         text,
          reversed_at         timestamptz,
          reversal_reason     text,
          CHECK (amount_paid <= gross),
          CHECK (amount_differs = (amount_paid <> net_payable)),
          CHECK (NOT amount_differs OR difference_reason IS NOT NULL),
          CHECK ((status = 'reversed') = (reversed_at IS NOT NULL)),
          CHECK (status <> 'reversed' OR reversal_reason IS NOT NULL)
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX ux_payments_live_per_ft ON payments (ft_ticket_id) WHERE status = 'recorded'")
    op.execute("CREATE INDEX ix_payments_vendor ON payments (vendor_id)")

    op.execute(
        """
        CREATE TABLE payment_adjustments (
          id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          ft_ticket_id      uuid NOT NULL REFERENCES tickets(id),
          kind              text NOT NULL CHECK (kind IN ('penalty_waiver','deduction','reversal')),
          amount            numeric(14,2),
          reason            text NOT NULL,
          payment_id        uuid REFERENCES payments(id),
          status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active','withdrawn')),
          withdrawn_by      text,
          withdrawn_at      timestamptz,
          withdrawn_reason  text,
          created_by        text NOT NULL,
          created_at        timestamptz NOT NULL DEFAULT now(),
          trace_id          uuid REFERENCES decision_traces(id),
          CHECK ((kind = 'reversal') = (amount IS NULL)),
          CHECK (amount IS NULL OR amount > 0),
          CHECK (kind <> 'reversal' OR payment_id IS NOT NULL),
          CHECK ((status = 'withdrawn') = (withdrawn_at IS NOT NULL)),
          CHECK (status <> 'withdrawn' OR (kind <> 'reversal' AND withdrawn_reason IS NOT NULL))
        )
        """
    )
    op.execute("CREATE INDEX ix_payment_adjustments_ft ON payment_adjustments (ft_ticket_id)")

    op.execute(
        """
        CREATE TABLE vendor_ratings (
          id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          vendor_id        uuid NOT NULL REFERENCES vendors(id),
          rating           numeric(2,1) CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
          previous_rating  numeric(2,1),
          orders           int NOT NULL,
          on_time          int NOT NULL,
          first_pass       int NOT NULL,
          exceptions       int NOT NULL,
          reason           text NOT NULL,
          ft_ticket_id     uuid REFERENCES tickets(id),
          payment_id       uuid REFERENCES payments(id),
          created_at       timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_vendor_ratings_vendor ON vendor_ratings (vendor_id, created_at)")

    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")


def downgrade() -> None:
    raise RuntimeError("p0014 is upgrade only (owner decision): payments are financial records.")
