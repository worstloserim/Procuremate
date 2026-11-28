"""Vendor quotes, RFQ replies (docs/P2P_DESIGN.md section 4 stage 6, sections 9, 11, 12, 13; Batch P2.2,
owner decisions 27 Nov).

  email_messages     inbound vendor replies: direction 'in', status 'received', linked to the RFQ vendor row
                     (rfq_vendor_id), the RFQ email it answers (in_reply_to) and who added it in the simulator
                     (received_by). flags: bank_details_sent, ... The stored body has bank details masked (A2).
  email_attachments  one row per attached PDF: sha256, size, pages, the extracted text (bank details masked) and
                     where the file is stored. stored = false when bank details were found (A2: the PDF is NOT kept,
                     only its hash and the masked text).
  quotes             one per vendor reply. A later reply supersedes the earlier one (is_current, superseded_by);
                     the earlier one is kept for history. status reading -> complete | incomplete | declined |
                     needs_review.
  quote_fields       one value per field of a quote, with where it came from (model | agent | default) and the
                     plain-code check (ok | needs_review | missing).
  rfqs               first_quote_noted_at: the requester's one "quotes are coming in" note.
  reminders          new kind quote_read (read one reply, P2P worker) with reminders.email_id.

Nothing is deleted (rule 11). User ids are Identity ids without a foreign key (rule 1).

Revision ID: p0008
Revises: p0007
Create Date: 2026-11-28
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0008"
down_revision: Union[str, Sequence[str], None] = "p0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_KINDS = ("'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry',"
             "'rfq_vendor_reminder','rfq_agent_check'")
KINDS = OLD_KINDS + ",'quote_read'"
FIELDS = "'unit_price','gst_percent','total','delivery_days','validity_days','payment_terms','currency'"


def upgrade() -> None:
    # ---------- inbound vendor replies on email_messages
    op.execute("ALTER TABLE email_messages DROP CONSTRAINT email_messages_status_check")
    op.execute("ALTER TABLE email_messages ADD CONSTRAINT email_messages_status_check "
               "CHECK (status IN ('queued','sent','failed','received'))")
    op.execute("ALTER TABLE email_messages ADD COLUMN rfq_vendor_id uuid REFERENCES rfq_vendors(id)")
    op.execute("ALTER TABLE email_messages ADD COLUMN in_reply_to text")
    op.execute("ALTER TABLE email_messages ADD COLUMN received_by uuid")
    op.execute("ALTER TABLE email_messages ADD COLUMN flags jsonb NOT NULL DEFAULT '{}'")
    op.execute("ALTER TABLE email_messages ADD CONSTRAINT email_messages_inbound_check "
               "CHECK (direction = 'out' OR (status = 'received' AND rfq_vendor_id IS NOT NULL))")
    op.execute("CREATE INDEX ix_email_messages_rfq_vendor ON email_messages (rfq_vendor_id) "
               "WHERE rfq_vendor_id IS NOT NULL")

    op.execute(
        """
        CREATE TABLE email_attachments (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          email_id        uuid NOT NULL REFERENCES email_messages(id),
          file_name       text NOT NULL,
          content_type    text NOT NULL,
          size_bytes      int NOT NULL CHECK (size_bytes > 0),
          sha256          text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
          pages           int CHECK (pages >= 0),
          extracted_text  text,                           -- text only, bank details masked
          problem         text CHECK (problem IN ('encrypted','too_many_pages','unreadable','no_text')),
          stored          boolean NOT NULL,               -- false: bank details found (A2), file not kept
          storage_key     text,
          created_at      timestamptz NOT NULL DEFAULT now(),
          CHECK (stored = (storage_key IS NOT NULL))
        )
        """
    )
    op.execute("CREATE INDEX ix_email_attachments_email ON email_attachments (email_id)")

    # ---------- quotes
    op.execute(
        """
        CREATE TABLE quotes (
          id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          rfq_vendor_id     uuid NOT NULL REFERENCES rfq_vendors(id),
          email_id          uuid NOT NULL UNIQUE REFERENCES email_messages(id),   -- one quote per reply
          status            text NOT NULL DEFAULT 'reading'
                            CHECK (status IN ('reading','complete','incomplete','declined','needs_review')),
          is_current        boolean NOT NULL DEFAULT true,
          superseded_by     uuid REFERENCES quotes(id),
          superseded_at     timestamptz,
          flags             jsonb NOT NULL DEFAULT '{}',
          read_attempts     int NOT NULL DEFAULT 0 CHECK (read_attempts >= 0),
          model             text,                          -- provider:model that read it
          read_at           timestamptz,
          missing_asked_at  timestamptz,                   -- the one "please send the missing fields" email
          completed_by      text,                          -- agent who marked it complete
          completed_at      timestamptz,
          created_at        timestamptz NOT NULL DEFAULT now(),
          updated_at        timestamptz NOT NULL DEFAULT now(),
          CHECK (is_current OR superseded_at IS NOT NULL)
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX ux_quotes_current ON quotes (rfq_vendor_id) WHERE is_current")
    op.execute(
        f"""
        CREATE TABLE quote_fields (
          quote_id      uuid NOT NULL REFERENCES quotes(id),
          field         text NOT NULL CHECK (field IN ({FIELDS})),
          value         text,                              -- numbers as plain decimal text
          source        text NOT NULL CHECK (source IN ('model','agent','default')),
          check_status  text NOT NULL CHECK (check_status IN ('ok','needs_review','missing')),
          reason        text,                              -- why it needs review
          set_by        text NOT NULL,                     -- 'bot' or the agent's user id
          set_at        timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY (quote_id, field),
          CHECK ((check_status = 'missing') = (value IS NULL))
        )
        """
    )

    op.execute("ALTER TABLE rfqs ADD COLUMN first_quote_noted_at timestamptz")

    # ---------- the P2P worker reads each reply once (B6)
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")
    op.execute("ALTER TABLE reminders ADD COLUMN email_id uuid REFERENCES email_messages(id)")
    op.execute("CREATE UNIQUE INDEX ux_reminders_email ON reminders (email_id, kind, seq) WHERE email_id IS NOT NULL")


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules). Fails if rows use the new values.
    op.execute("DROP INDEX IF EXISTS ux_reminders_email")
    op.execute("ALTER TABLE reminders DROP COLUMN IF EXISTS email_id")
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({OLD_KINDS}))")
    op.execute("ALTER TABLE rfqs DROP COLUMN IF EXISTS first_quote_noted_at")
    op.execute("DROP TABLE IF EXISTS quote_fields")
    op.execute("DROP TABLE IF EXISTS quotes")
    op.execute("DROP TABLE IF EXISTS email_attachments")
    op.execute("DROP INDEX IF EXISTS ix_email_messages_rfq_vendor")
    op.execute("ALTER TABLE email_messages DROP CONSTRAINT IF EXISTS email_messages_inbound_check")
    for column in ("flags", "received_by", "in_reply_to", "rfq_vendor_id"):
        op.execute(f"ALTER TABLE email_messages DROP COLUMN IF EXISTS {column}")
    op.execute("ALTER TABLE email_messages DROP CONSTRAINT email_messages_status_check")
    op.execute("ALTER TABLE email_messages ADD CONSTRAINT email_messages_status_check "
               "CHECK (status IN ('queued','sent','failed'))")
