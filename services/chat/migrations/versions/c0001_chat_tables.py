"""chat tables: conversations, messages, outbox

Revision ID: c0001
Revises:
Create Date: 2026-11-15
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE conversations (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          user_id         uuid NOT NULL,
          title           varchar(120) NOT NULL,
          status          varchar(20) NOT NULL DEFAULT 'active'
                          CHECK (status IN ('active','archived')),
          created_at      timestamptz NOT NULL DEFAULT now(),
          last_message_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_conversations_user ON conversations (user_id, last_message_at DESC)")
    op.execute(
        """
        CREATE TABLE messages (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
          user_id         uuid NOT NULL,
          role            varchar(20) NOT NULL CHECK (role IN ('user','assistant')),
          content         text NOT NULL,
          status          varchar(30),
          intent          varchar(30),
          from_cache      boolean NOT NULL DEFAULT false,
          model           varchar(100),
          prompt_version  varchar(30),
          input_tokens    int,
          output_tokens   int,
          latency_ms      int,
          citations       jsonb NOT NULL DEFAULT '[]'::jsonb,
          request_id      text,
          created_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_messages_conversation ON messages (conversation_id, created_at)")
    op.execute(
        """
        CREATE TABLE outbox_events (
          id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          event_id      uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
          event_type    text NOT NULL,
          payload       jsonb NOT NULL,
          request_id    text,
          occurred_at   timestamptz NOT NULL DEFAULT now(),
          sent_at       timestamptz,
          attempts      int NOT NULL DEFAULT 0
        )
        """
    )
    op.execute("CREATE INDEX ix_outbox_unsent ON outbox_events (id) WHERE sent_at IS NULL")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS outbox_events")
    op.execute("DROP TABLE IF EXISTS messages")
    op.execute("DROP TABLE IF EXISTS conversations")
