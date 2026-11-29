"""Three-way match, finance tracking (FT) and exception (EX) tickets, returns (docs/P2P_DESIGN.md section 4 stage 10,
sections 5, 6, 13; Batch P3.2, owner decisions 28/29 Nov).

  ft_ticket_seq / ex_ticket_seq   FT + 7 digits and EX + 7 digits, each from its own sequence, never reused.
  tickets                 ticket_type finance_tracking | exception. UNIQUE (requisition_id, ticket_type) becomes a
                          partial unique index without 'exception': one RT, one PT and one FT per purchase, but a
                          purchase may have several EX tickets over time.
  delivery_rounds         a confirmation round: round 1 = the first invoice (P3.1), round n+1 = a replacement or the
                          rest of a short delivery. Round-1 rows are inserted for every existing first invoice.
  delivery_confirmations  round (old rows = 1); UNIQUE (ticket_id) becomes UNIQUE (ticket_id, round).
  invoices                status superseded (a corrected invoice replaced it) | set_aside (agent, with a reason).
                          The duplicate index skips only superseded rows (owner, 29 Nov): a set-aside invoice keeps
                          its number, so the same number again is still a duplicate on any PO.
  email_messages          dismissed_* (agent dismisses an invoice email with a wrong reference, with a reason).
  match_results           one row per match run, never deleted; UNIQUE (invoice, confirmation, basis).
  exceptions              one row per EX ticket: kind mismatch | short | return, status open | resolved.
  reminders               kind match_due: the P2P worker runs the match once for open RTs that already have an
                          invoice and a confirmation (inserted here, as p0011 did for fresh_rfq).

Upgrade only. Nothing is deleted (rule 11).

Revision ID: p0013
Revises: p0012
Create Date: 2026-11-29
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0013"
down_revision: Union[str, Sequence[str], None] = "p0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KINDS = ("'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry',"
         "'rfq_vendor_reminder','rfq_agent_check','quote_read','rfq_finalise_due','quote_validity',"
         "'po_vendor_reminder','po_agent_alert','po_reply_read','fresh_rfq',"
         "'invoice_read','delivery_reminder','delivery_agent_alert','match_due'")


def upgrade() -> None:
    # ---- tickets: FT and EX
    op.execute("CREATE SEQUENCE ft_ticket_seq START 1 MINVALUE 1 MAXVALUE 9999999 NO CYCLE")
    op.execute("CREATE SEQUENCE ex_ticket_seq START 1 MINVALUE 1 MAXVALUE 9999999 NO CYCLE")
    op.execute("ALTER TABLE tickets DROP CONSTRAINT tickets_ticket_type_check")
    op.execute("ALTER TABLE tickets ADD CONSTRAINT tickets_ticket_type_check "
               "CHECK (ticket_type IN ('rt','procurement','finance_tracking','exception'))")
    op.execute("ALTER TABLE tickets DROP CONSTRAINT tickets_requisition_id_ticket_type_key")
    op.execute("CREATE UNIQUE INDEX ux_tickets_requisition_type ON tickets (requisition_id, ticket_type) "
               "WHERE ticket_type <> 'exception'")

    # ---- invoices: superseded and set aside
    op.execute("ALTER TABLE invoices DROP CONSTRAINT invoices_status_check")
    op.execute("ALTER TABLE invoices ADD CONSTRAINT invoices_status_check "
               "CHECK (status IN ('complete','needs_review','superseded','set_aside'))")
    op.execute("ALTER TABLE invoices ADD COLUMN superseded_by uuid REFERENCES invoices(id)")
    op.execute("ALTER TABLE invoices ADD COLUMN set_aside_by text")
    op.execute("ALTER TABLE invoices ADD COLUMN set_aside_at timestamptz")
    op.execute("ALTER TABLE invoices ADD COLUMN set_aside_reason text")
    op.execute("ALTER TABLE invoices ADD CONSTRAINT invoices_set_aside_check "
               "CHECK (status <> 'set_aside' OR set_aside_reason IS NOT NULL)")
    op.execute("DROP INDEX ux_invoices_vendor_number")
    op.execute("CREATE UNIQUE INDEX ux_invoices_vendor_number ON invoices (vendor_id, invoice_number_norm) "
               "WHERE invoice_number_norm IS NOT NULL AND status <> 'superseded'")

    # ---- email_messages: dismiss an invoice email with a wrong reference
    op.execute("ALTER TABLE email_messages ADD COLUMN dismissed_at timestamptz")
    op.execute("ALTER TABLE email_messages ADD COLUMN dismissed_by text")
    op.execute("ALTER TABLE email_messages ADD COLUMN dismiss_reason text")

    # ---- confirmation rounds
    op.execute(
        """
        CREATE TABLE delivery_rounds (
          id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_id        uuid NOT NULL REFERENCES tickets(id),
          round            int NOT NULL CHECK (round >= 1),
          po_id            uuid NOT NULL REFERENCES purchase_orders(id),
          invoice_id       uuid REFERENCES invoices(id),
          started_by       text NOT NULL CHECK (started_by IN ('vendor_email','agent')),
          started_by_user  text,                    -- the agent's user id when started_by = agent
          email_id         uuid REFERENCES email_messages(id),
          reason           text,
          created_at       timestamptz NOT NULL DEFAULT now(),
          UNIQUE (ticket_id, round),
          CHECK (started_by = 'vendor_email' OR reason IS NOT NULL)
        )
        """
    )
    op.execute(
        """
        INSERT INTO delivery_rounds (ticket_id, round, po_id, invoice_id, started_by, email_id, created_at)
        SELECT i.ticket_id, 1, i.po_id, i.id, 'vendor_email', i.email_id, i.created_at
        FROM invoices i WHERE i.starts_confirmation
        """
    )
    op.execute("ALTER TABLE delivery_confirmations ADD COLUMN round int NOT NULL DEFAULT 1 CHECK (round >= 1)")
    op.execute("ALTER TABLE delivery_confirmations DROP CONSTRAINT delivery_confirmations_ticket_id_key")
    op.execute("ALTER TABLE delivery_confirmations ADD CONSTRAINT delivery_confirmations_ticket_round_key "
               "UNIQUE (ticket_id, round)")

    # ---- match results and exceptions
    op.execute(
        """
        CREATE TABLE match_results (
          id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_id        uuid NOT NULL REFERENCES tickets(id),        -- the RT
          po_id            uuid NOT NULL REFERENCES purchase_orders(id),
          invoice_id       uuid NOT NULL REFERENCES invoices(id),
          confirmation_id  uuid NOT NULL REFERENCES delivery_confirmations(id),
          round            int NOT NULL,
          passed           boolean NOT NULL,
          differences      jsonb NOT NULL DEFAULT '[]',   -- [{line_no, field, po, invoice, received}]
          tolerance_inr    numeric(14,2) NOT NULL,
          basis            text NOT NULL CHECK (basis IN ('po_qty','received_qty')),
          trigger          text NOT NULL,
          ex_ticket_id     uuid REFERENCES tickets(id),
          created_at       timestamptz NOT NULL DEFAULT now(),
          UNIQUE (invoice_id, confirmation_id, basis)
        )
        """
    )
    op.execute("CREATE INDEX ix_match_results_ticket ON match_results (ticket_id, created_at)")
    op.execute(
        """
        CREATE TABLE exceptions (
          id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ex_ticket_id            uuid NOT NULL UNIQUE REFERENCES tickets(id),
          ft_ticket_id            uuid NOT NULL REFERENCES tickets(id),
          rt_ticket_id            uuid NOT NULL REFERENCES tickets(id),
          po_id                   uuid NOT NULL REFERENCES purchase_orders(id),
          kind                    text NOT NULL CHECK (kind IN ('mismatch','short','return')),
          status                  text NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved')),
          first_match_id          uuid NOT NULL REFERENCES match_results(id),
          last_match_id           uuid NOT NULL REFERENCES match_results(id),
          vendor_emailed_at       timestamptz,
          returned_on             date,
          return_note             text,
          rest_expected           boolean NOT NULL DEFAULT false,
          undelivered_closed_qty  numeric(12,3),
          undelivered_reason      text,
          resolution              text CHECK (resolution IN ('match_passed','agent_resolved')),
          resolved_by             text,
          resolved_at             timestamptz,
          reason                  text,
          created_at              timestamptz NOT NULL DEFAULT now(),
          updated_at              timestamptz NOT NULL DEFAULT now(),
          CHECK ((status = 'open') = (resolution IS NULL)),
          CHECK (resolution IS DISTINCT FROM 'agent_resolved' OR reason IS NOT NULL)
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX ux_exceptions_open_per_ft ON exceptions (ft_ticket_id) WHERE status = 'open'")
    op.execute("CREATE INDEX ix_exceptions_rt ON exceptions (rt_ticket_id)")

    # ---- reminders: the one-time catch-up match
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")
    op.execute(
        """
        INSERT INTO reminders (kind, ticket_id, po_id, seq, due_at)
        SELECT 'match_due', t.id, po.id, 1, now()
        FROM tickets t JOIN purchase_orders po ON po.ticket_id = t.id
        WHERE t.ticket_type = 'rt' AND t.status NOT IN ('closed','cancelled')
          AND EXISTS (SELECT 1 FROM delivery_confirmations dc WHERE dc.ticket_id = t.id)
          AND EXISTS (SELECT 1 FROM invoices i WHERE i.po_id = po.id)
        """
    )


def downgrade() -> None:
    raise RuntimeError("p0013 is upgrade only (owner decision): match results and exceptions are financial records.")
