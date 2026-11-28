"""Finalise the quote, stage 7 (docs/P2P_DESIGN.md section 4 stage 7, sections 6, 7, 10, 13, 14; Batch P2.3,
owner decisions 28 Nov).

  selections   one row per RFQ: the bot's recommendation (plain rule, its inputs and trace) and the agent's
               choice (quote, vendor, amounts excl. and incl. GST, reason, trace). status:
                 no_usable_quote      no complete, valid quote yet (agent alerted; "Go ahead" tries again)
                 recommended          waiting for the agent
                 on_hold_budget       chosen, but the project budget is short (agent: "Check budget again")
                 awaiting_reapproval  chosen amount > 10% above the approved amount: partner round 2
                 ready_for_po         chosen; the purchase order comes in P2.4
                 closed               round 2 rejected or expired (the ticket is closed)
  rfqs         closed_at (the RFQ closes when the agent finalises; later replies are refused as today)
  reminders    new kinds rfq_finalise_due (48 h) and quote_validity (the chosen quote expires before the PO)
               Every RFQ that is still open gets its 48 h reminder now (insert only).

Nothing is deleted (rule 11). User ids are Identity ids without a foreign key (rule 1).

Revision ID: p0009
Revises: p0008
Create Date: 2026-11-28
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0009"
down_revision: Union[str, Sequence[str], None] = "p0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_KINDS = ("'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry',"
             "'rfq_vendor_reminder','rfq_agent_check','quote_read'")
KINDS = OLD_KINDS + ",'rfq_finalise_due','quote_validity'"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE selections (
          id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          rfq_id                 uuid NOT NULL UNIQUE REFERENCES rfqs(id),
          ticket_id              uuid NOT NULL REFERENCES tickets(id),
          status                 text NOT NULL CHECK (status IN ('no_usable_quote','recommended','on_hold_budget',
                                                                 'awaiting_reapproval','ready_for_po','closed')),
          trigger                text NOT NULL CHECK (trigger IN ('all_answered','go_ahead','timer_48h')),
          recommended_quote_id   uuid REFERENCES quotes(id),
          rule                   text,                    -- the one-line reason of the pick
          meets_need_by          boolean,
          inputs                 jsonb NOT NULL DEFAULT '[]',   -- the usable quotes compared
          recommended_at         timestamptz,
          recommend_trace_id     uuid REFERENCES decision_traces(id),
          chosen_quote_id        uuid REFERENCES quotes(id),
          vendor_id              uuid REFERENCES vendors(id),
          amount_excl_gst        numeric(14,2),           -- unit price x quantity: the basis of every check (A3)
          amount_incl_gst        numeric(14,2),
          approved_amount        numeric(14,2),           -- what the partner approved before (excl. GST)
          increase_pct           numeric(7,2),
          chosen_by              text,
          chosen_at              timestamptz,
          reason                 text,                    -- required when the choice is not the recommendation
          finalise_trace_id      uuid REFERENCES decision_traces(id),
          reapproval_id          uuid REFERENCES partner_approvals(id),
          quote_expires_at       timestamptz,
          created_at             timestamptz NOT NULL DEFAULT now(),
          updated_at             timestamptz NOT NULL DEFAULT now(),
          CHECK (status IN ('no_usable_quote','recommended') OR chosen_quote_id IS NOT NULL),
          CHECK (status <> 'recommended' OR recommended_quote_id IS NOT NULL)
        )
        """
    )
    op.execute("CREATE INDEX ix_selections_ticket ON selections (ticket_id)")
    op.execute("ALTER TABLE rfqs ADD COLUMN closed_at timestamptz")

    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")
    # A6: RFQs sent before this batch get their 48 h reminder (sent_at + 48 h; the worker applies no TIME_SCALE
    # here because the hours were fixed when the RFQ was sent: due_at - sent_at = 24 h stays, 48 h = 2 x that).
    op.execute(
        """
        INSERT INTO reminders (kind, ticket_id, rfq_id, seq, due_at)
        SELECT 'rfq_finalise_due', r.ticket_id, r.id, 1, r.sent_at + 2 * (r.due_at - r.sent_at)
          FROM rfqs r
         WHERE r.status = 'open' AND r.vendors_asked > 0
           AND NOT EXISTS (SELECT 1 FROM reminders m WHERE m.rfq_id = r.id AND m.kind = 'rfq_finalise_due')
        """
    )


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules). Fails if rows use the new values.
    op.execute("DELETE FROM reminders WHERE kind IN ('rfq_finalise_due','quote_validity')")
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({OLD_KINDS}))")
    op.execute("ALTER TABLE rfqs DROP COLUMN IF EXISTS closed_at")
    op.execute("DROP TABLE IF EXISTS selections")
