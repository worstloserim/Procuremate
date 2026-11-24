"""Purchase requests and tickets: requisitions, requisition_lines, tickets, ticket_links, ticket_notes,
ticket_status_history, proc_ticket_seq (docs/P2P_DESIGN.md sections 4, 5, 11, 13; Batch P1.4).

User ids (requester, manager, partner, agent) are Identity ids with NO foreign key (rule 1).
Nothing here is deleted (rule 11). Notes and status history are only ever added, never changed.

Revision ID: p0004
Revises: p0003
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0004"
down_revision: Union[str, Sequence[str], None] = "p0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TICKET_STATUSES = ("'new','awaiting_partner_approval','awaiting_vendor_details','in_progress','pending',"
                   "'closed','cancelled'")


def upgrade() -> None:
    # Procurement tickets: PT + 7 digits (owner decision, 24 Nov; section 14). Same rules as rt_ticket_seq.
    op.execute("CREATE SEQUENCE proc_ticket_seq START 1 MINVALUE 1 MAXVALUE 9999999 NO CYCLE")

    # One purchase request (stages 1 to 4). request_id = the Chat request that asked for the estimate,
    # UNIQUE so a retried call returns the same request (rule 12).
    op.execute(
        """
        CREATE TABLE requisitions (
          id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          request_id         text NOT NULL UNIQUE,
          requester_id       uuid NOT NULL,                    -- Identity ids, no foreign keys
          manager_id         uuid,
          partner_id         uuid,                             -- approver = project owner (set at the codes step)
          project_id         uuid REFERENCES projects(id),
          task_id            uuid REFERENCES tasks(id),
          need_by            date NOT NULL,
          delivery_location  text NOT NULL,
          status             text NOT NULL DEFAULT 'draft'
                             CHECK (status IN ('draft','codes_ok','on_hold_budget','submitted')),
          no_vendor          boolean NOT NULL DEFAULT false,
          estimate_total     numeric(14,2),                    -- highest active price x quantity, GST excluded
          estimate_low       numeric(14,2),                    -- lowest active price x quantity
          estimate_basis     jsonb NOT NULL DEFAULT '{}',      -- the vendor prices used
          estimate_trace_id  uuid REFERENCES decision_traces(id),
          self_approval      boolean NOT NULL DEFAULT false,
          created_at         timestamptz NOT NULL DEFAULT now(),
          updated_at         timestamptz NOT NULL DEFAULT now(),
          CHECK (no_vendor OR estimate_total IS NOT NULL)
        )
        """
    )
    op.execute("CREATE INDEX ix_requisitions_requester ON requisitions (requester_id, created_at DESC)")

    op.execute(
        """
        CREATE TABLE requisition_lines (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          requisition_id  uuid NOT NULL REFERENCES requisitions(id),
          line_no         int NOT NULL CHECK (line_no > 0),
          item_id         uuid NOT NULL REFERENCES items(id),
          quantity        numeric(12,3) NOT NULL CHECK (quantity > 0),
          unit_price      numeric(14,2),                       -- NULL when no vendor exists
          line_total      numeric(14,2),
          UNIQUE (requisition_id, line_no)
        )
        """
    )

    # RT tickets (requester's) and PT tickets (procurement). Finance tracking and exception tickets come later.
    op.execute(
        f"""
        CREATE TABLE tickets (
          id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_number      text NOT NULL UNIQUE,
          ticket_type        text NOT NULL CHECK (ticket_type IN ('rt','procurement')),
          requisition_id     uuid NOT NULL REFERENCES requisitions(id),
          requester_id       uuid NOT NULL,
          status             text NOT NULL CHECK (status IN ({TICKET_STATUSES})),
          assigned_agent_id  uuid,                             -- Identity id of the finance agent
          assigned_at        timestamptz,
          created_at         timestamptz NOT NULL DEFAULT now(),
          updated_at         timestamptz NOT NULL DEFAULT now(),
          closed_at          timestamptz,
          UNIQUE (requisition_id, ticket_type)
        )
        """
    )
    op.execute("CREATE INDEX ix_tickets_requester ON tickets (requester_id, created_at DESC)")
    # assignment by load: open tickets per agent
    op.execute("CREATE INDEX ix_tickets_agent_open ON tickets (assigned_agent_id) "
               "WHERE status NOT IN ('closed','cancelled')")

    op.execute(
        """
        CREATE TABLE ticket_links (
          parent_ticket_id  uuid NOT NULL REFERENCES tickets(id),
          child_ticket_id   uuid NOT NULL REFERENCES tickets(id),
          link_type         text NOT NULL CHECK (link_type IN ('procurement','finance_tracking','exception')),
          created_at        timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY (parent_ticket_id, child_ticket_id)
        )
        """
    )

    # Work notes are internal (never emailed); customer notes are emailed to the requester, manager in CC
    # (section 5). The mail batch sends 'queued' customer notes.
    op.execute(
        """
        CREATE TABLE ticket_notes (
          id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          ticket_id     uuid NOT NULL REFERENCES tickets(id),
          note_type     text NOT NULL CHECK (note_type IN ('work','customer')),
          body          text NOT NULL,
          author_id     text NOT NULL,                         -- user id, or 'bot'
          author_type   text NOT NULL CHECK (author_type IN ('person','bot')),
          on_behalf_of  uuid,
          email_status  text CHECK (email_status IN ('queued','sent','failed')),
          created_at    timestamptz NOT NULL DEFAULT now(),
          CHECK ((note_type = 'work') = (email_status IS NULL))  -- a work note is never emailed
        )
        """
    )
    op.execute("CREATE INDEX ix_ticket_notes_ticket ON ticket_notes (ticket_id, id)")

    op.execute(
        f"""
        CREATE TABLE ticket_status_history (
          id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          ticket_id        uuid NOT NULL REFERENCES tickets(id),
          old_status       text,
          new_status       text NOT NULL CHECK (new_status IN ({TICKET_STATUSES})),
          changed_by       text NOT NULL,                      -- user id, or 'bot'
          changed_by_type  text NOT NULL CHECK (changed_by_type IN ('person','bot')),
          on_behalf_of     uuid,
          reason           text,
          created_at       timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_ticket_history_ticket ON ticket_status_history (ticket_id, id)")


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules).
    op.execute("DROP TABLE IF EXISTS ticket_status_history")
    op.execute("DROP TABLE IF EXISTS ticket_notes")
    op.execute("DROP TABLE IF EXISTS ticket_links")
    op.execute("DROP TABLE IF EXISTS tickets")
    op.execute("DROP TABLE IF EXISTS requisition_lines")
    op.execute("DROP TABLE IF EXISTS requisitions")
    op.execute("DROP SEQUENCE IF EXISTS proc_ticket_seq")
