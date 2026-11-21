"""handoff_requests, handoff_events, outbox_events (design: Service LLD Human Support)

Revision ID: s0001
Revises:
Create Date: 2026-11-15
"""
from typing import Sequence, Union

from alembic import op

revision: str = "s0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE handoff_requests (
          id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          request_id       uuid NOT NULL UNIQUE,          -- from Chat: makes creation idempotent
          conversation_id  uuid NOT NULL,                 -- id only, no foreign key
          user_id          uuid NOT NULL,                 -- the employee
          question         text NOT NULL,                 -- masked before it is sent
          chat_summary     text,
          recent_messages  jsonb NOT NULL DEFAULT '[]',   -- last 6 messages, masked
          reason           text NOT NULL,
          status           text NOT NULL DEFAULT 'open'
                           CHECK (status IN ('open','claimed','resolved','cancelled')),
          claimed_by       uuid,
          claim_expires_at timestamptz,
          created_at       timestamptz NOT NULL DEFAULT now(),
          claimed_at       timestamptz,
          resolved_at      timestamptz
        )
        """
    )
    op.execute("CREATE INDEX ix_handoff_queue ON handoff_requests (created_at) WHERE status = 'open'")
    op.execute("CREATE INDEX ix_handoff_claimed ON handoff_requests (claimed_by, status) WHERE status = 'claimed'")
    op.execute("CREATE INDEX ix_handoff_user ON handoff_requests (user_id, created_at DESC)")
    op.execute(
        """
        CREATE TABLE handoff_events (
          id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          handoff_id  uuid NOT NULL REFERENCES handoff_requests(id),
          event_type  text NOT NULL,   -- created, claimed, released, lease_expired, renewed, replied, cancelled
          actor_id    uuid,
          body        text,
          created_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_handoff_events_handoff ON handoff_events (handoff_id, created_at)")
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


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS outbox_events")
    op.execute("DROP TABLE IF EXISTS handoff_events")
    op.execute("DROP TABLE IF EXISTS handoff_requests")
