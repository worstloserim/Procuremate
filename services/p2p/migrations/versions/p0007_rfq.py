"""Request for quotation, RFQ out (docs/P2P_DESIGN.md section 4 stage 6, sections 7, 11, 13; Batch P2.1,
owner decisions 27 Nov).

  rfqs            one row per RT ticket and round: when it was sent, when the quotes are due (24 hours)
  rfq_vendors     one row per RFQ and vendor: sent | replied | no_reply | declined | not_sent (no quote email)
                  P2.1 writes only sent and not_sent; the others come with quote reading (P2.2) and the 48 h step
  reminders       new kinds rfq_vendor_reminder (18 h) and rfq_agent_check (24 h), and an rfq_id
  email_messages  vendor_id: a vendor email is linked to its vendor (audit events name the vendor code, never an
                  address)

Nothing is deleted (rule 11). User ids are Identity ids without a foreign key (rule 1).

Revision ID: p0007
Revises: p0006
Create Date: 2026-11-27
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0007"
down_revision: Union[str, Sequence[str], None] = "p0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_KINDS = "'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry'"
KINDS = OLD_KINDS + ",'rfq_vendor_reminder','rfq_agent_check'"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE rfqs (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_id       uuid NOT NULL REFERENCES tickets(id),
          requisition_id  uuid NOT NULL REFERENCES requisitions(id),
          round           int NOT NULL DEFAULT 1 CHECK (round > 0),
          status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
          sent_at         timestamptz NOT NULL,
          due_at          timestamptz NOT NULL,           -- sent_at + 24 hours (RFQ_QUOTE_HOURS / TIME_SCALE)
          vendors_mapped  int NOT NULL CHECK (vendors_mapped >= 0),   -- active vendors mapped to the item
          vendors_asked   int NOT NULL CHECK (vendors_asked >= 0),    -- of those, emailed (had a quote email)
          min_quotes      int NOT NULL CHECK (min_quotes > 0),        -- MIN_QUOTES at the time (default 3)
          created_at      timestamptz NOT NULL DEFAULT now(),
          UNIQUE (ticket_id, round),                      -- rule 12: the same RFQ again is the saved one
          CHECK (vendors_asked <= vendors_mapped)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE rfq_vendors (
          id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          rfq_id      uuid NOT NULL REFERENCES rfqs(id),
          vendor_id   uuid NOT NULL REFERENCES vendors(id),
          status      text NOT NULL CHECK (status IN ('sent','replied','no_reply','declined','not_sent')),
          reason      text,                               -- not_sent: no_quote_email
          message_id  text,                               -- email_messages.message_id of the RFQ email
          sent_at     timestamptz,
          due_at      timestamptz,
          replied_at  timestamptz,
          created_at  timestamptz NOT NULL DEFAULT now(),
          UNIQUE (rfq_id, vendor_id),
          CHECK (status <> 'not_sent' OR reason IS NOT NULL),
          CHECK (status = 'not_sent' OR (message_id IS NOT NULL AND sent_at IS NOT NULL AND due_at IS NOT NULL))
        )
        """
    )

    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")
    op.execute("ALTER TABLE reminders ADD COLUMN rfq_id uuid REFERENCES rfqs(id)")
    op.execute("CREATE UNIQUE INDEX ux_reminders_rfq ON reminders (rfq_id, kind, seq) WHERE rfq_id IS NOT NULL")

    op.execute("ALTER TABLE email_messages ADD COLUMN vendor_id uuid REFERENCES vendors(id)")


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules). Fails if rows use the new values.
    op.execute("ALTER TABLE email_messages DROP COLUMN IF EXISTS vendor_id")
    op.execute("DROP INDEX IF EXISTS ux_reminders_rfq")
    op.execute("ALTER TABLE reminders DROP COLUMN IF EXISTS rfq_id")
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({OLD_KINDS}))")
    op.execute("DROP TABLE IF EXISTS rfq_vendors")
    op.execute("DROP TABLE IF EXISTS rfqs")
