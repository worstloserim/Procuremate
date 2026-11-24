"""settings, outbox_events, rt_ticket_seq, decision_traces, trace_links (docs/P2P_DESIGN.md sections 5, 10, 11)

No business tables yet; they come in later batches.

Revision ID: p0001
Revises:
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Client-changeable settings (section 14). .env defaults apply until a row exists.
    op.execute(
        """
        CREATE TABLE settings (
          key         text PRIMARY KEY,
          value       jsonb NOT NULL,
          updated_at  timestamptz NOT NULL DEFAULT now(),
          updated_by  uuid                              -- Identity user id, no foreign key
        )
        """
    )
    # Same shape as the other services' outbox (rule 10).
    op.execute(
        """
        CREATE TABLE outbox_events (
          id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          event_id    uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
          event_type  text NOT NULL,
          payload     jsonb NOT NULL,
          request_id  text,
          occurred_at timestamptz NOT NULL DEFAULT now(),
          sent_at     timestamptz,
          attempts    int NOT NULL DEFAULT 0
        )
        """
    )
    op.execute("CREATE INDEX ix_outbox_unsent ON outbox_events (occurred_at) WHERE sent_at IS NULL")

    # RT + 7 digits (section 5): never reused; NO CYCLE so it stops instead of wrapping at 9,999,999.
    op.execute("CREATE SEQUENCE rt_ticket_seq START 1 MINVALUE 1 MAXVALUE 9999999 NO CYCLE")

    # Context graph (section 10): decision traces + links to ticket, vendor, item, project.
    op.execute(
        """
        CREATE TABLE decision_traces (
          id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          created_at       timestamptz NOT NULL DEFAULT now(),
          kind             text NOT NULL,
          trigger          text NOT NULL,
          context          jsonb NOT NULL DEFAULT '{}',
          proposal         jsonb NOT NULL DEFAULT '{}',
          resolution       jsonb NOT NULL DEFAULT '{}',
          outcome          jsonb,                       -- filled in later
          decided_by       text NOT NULL,               -- user id or 'bot'
          decided_by_type  text NOT NULL CHECK (decided_by_type IN ('person','bot')),
          request_id       text
        )
        """
    )
    op.execute("CREATE INDEX ix_traces_kind ON decision_traces (kind, created_at DESC)")
    op.execute(
        """
        CREATE TABLE trace_links (
          trace_id     uuid NOT NULL REFERENCES decision_traces(id),
          entity_type  text NOT NULL CHECK (entity_type IN ('ticket','vendor','item','project')),
          entity_id    text NOT NULL,
          PRIMARY KEY (trace_id, entity_type, entity_id)
        )
        """
    )
    # "last 5 purchases of this item", "this vendor's past mismatches": plain SQL by entity
    op.execute("CREATE INDEX ix_trace_links_entity ON trace_links (entity_type, entity_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS trace_links")
    op.execute("DROP TABLE IF EXISTS decision_traces")
    op.execute("DROP SEQUENCE IF EXISTS rt_ticket_seq")
    op.execute("DROP TABLE IF EXISTS outbox_events")
    op.execute("DROP TABLE IF EXISTS settings")
