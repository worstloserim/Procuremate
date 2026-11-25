"""Partner approval: partner_approvals, reminders, email_messages (docs/P2P_DESIGN.md sections 4 stage 5, 7, 11,
13; Batch P1.6).

  partner_approvals  one approval request per ticket and round (round 2 = the 10% re-approval of Phase 2)
  reminders          due timers that the P2P worker runs (day 1 and 2 notes, day 3 expiry); generic, so the RFQ and
                     delivery timers of later phases use the same table
  email_messages     the mail simulator writes here in the same transaction as the change (owner decision Q3,
                     25 Nov), so the API and the worker see the same mail. MAIL_MODE=graph uses it later as well.

User ids are Identity ids with NO foreign key (rule 1). Nothing here is deleted (rule 11): a reminder that is no
longer needed is marked 'cancelled'.

Revision ID: p0005
Revises: p0004
Create Date: 2026-11-25
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0005"
down_revision: Union[str, Sequence[str], None] = "p0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE partner_approvals (
          id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_id        uuid NOT NULL REFERENCES tickets(id),
          round            int NOT NULL DEFAULT 1 CHECK (round > 0),
          requisition_id   uuid NOT NULL REFERENCES requisitions(id),
          partner_id       uuid NOT NULL,                   -- the project owner when it was sent (Identity id)
          requester_id     uuid NOT NULL,
          requester_name   text,                            -- work name only, for the Approvals tab
          self_approval    boolean NOT NULL DEFAULT false,
          amount           numeric(14,2),                   -- the amount the partner approves (GST excluded)
          amount_basis     text NOT NULL DEFAULT 'estimate' CHECK (amount_basis IN ('estimate','final_quote')),
          status           text NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending','approved','rejected','expired')),
          channel          text CHECK (channel IN ('approvals_tab','email_link')),
          decided_by       text,                            -- partner user id, or 'bot' (expired)
          decided_at       timestamptz,
          reason           text,                            -- rejection reason (required for a rejection)
          exception_reason text,                            -- set when the owner check failed (exception route)
          exception_at     timestamptz,
          trace_id         uuid REFERENCES decision_traces(id),
          sent_at          timestamptz NOT NULL DEFAULT now(),
          expires_at       timestamptz NOT NULL,
          UNIQUE (ticket_id, round),
          CHECK (status <> 'rejected' OR reason IS NOT NULL),
          CHECK ((status = 'pending') = (decided_at IS NULL))
        )
        """
    )
    op.execute("CREATE INDEX ix_approvals_partner ON partner_approvals (partner_id, status, sent_at DESC)")

    op.execute(
        """
        CREATE TABLE reminders (
          id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          kind         text NOT NULL CHECK (kind IN ('approval_reminder','approval_expiry')),
          ticket_id    uuid NOT NULL REFERENCES tickets(id),
          approval_id  uuid REFERENCES partner_approvals(id),
          seq          int NOT NULL DEFAULT 1,              -- day number for approval reminders
          due_at       timestamptz NOT NULL,
          status       text NOT NULL DEFAULT 'due' CHECK (status IN ('due','done','cancelled')),
          done_at      timestamptz,
          created_at   timestamptz NOT NULL DEFAULT now(),
          UNIQUE (approval_id, kind, seq)
        )
        """
    )
    op.execute("CREATE INDEX ix_reminders_due ON reminders (due_at) WHERE status = 'due'")
    op.execute("CREATE INDEX ix_reminders_ticket ON reminders (ticket_id) WHERE status = 'due'")

    op.execute(
        """
        CREATE TABLE email_messages (
          id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          message_id    text NOT NULL UNIQUE,
          direction     text NOT NULL DEFAULT 'out' CHECK (direction IN ('out','in')),
          mail_mode     text NOT NULL CHECK (mail_mode IN ('simulator','graph')),
          kind          text NOT NULL,                      -- approval_request, ... (later: rfq, po, customer_note)
          ticket_id     uuid REFERENCES tickets(id),
          from_address  text,
          to_addresses  text[] NOT NULL DEFAULT '{}',
          cc_addresses  text[] NOT NULL DEFAULT '{}',
          to_user_ids   uuid[] NOT NULL DEFAULT '{}',       -- audit events name people by id, never by address
          cc_user_ids   uuid[] NOT NULL DEFAULT '{}',
          subject       text NOT NULL,
          body          text NOT NULL,
          status        text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sent','failed')),
          created_at    timestamptz NOT NULL DEFAULT now(),
          sent_at       timestamptz
        )
        """
    )
    op.execute("CREATE INDEX ix_email_messages_created ON email_messages (created_at DESC)")
    op.execute("CREATE INDEX ix_email_messages_ticket ON email_messages (ticket_id)")


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules).
    op.execute("DROP TABLE IF EXISTS email_messages")
    op.execute("DROP TABLE IF EXISTS reminders")
    op.execute("DROP TABLE IF EXISTS partner_approvals")
