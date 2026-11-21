"""memory (conversation summaries with embeddings), feedback, archived_at

Revision ID: c0002
Revises: c0001
Create Date: 2026-11-15
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c0002"
down_revision: Union[str, Sequence[str], None] = "c0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("ALTER TABLE conversations ADD COLUMN archived_at timestamptz")
    op.execute(
        """
        CREATE TABLE conversation_summaries (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
          user_id         uuid NOT NULL,
          content         text NOT NULL,
          message_count   int NOT NULL,          -- messages covered by this summary
          embedding       vector(768),
          created_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_summaries_conversation ON conversation_summaries (conversation_id, created_at DESC)")
    op.execute("CREATE INDEX idx_summaries_user ON conversation_summaries (user_id)")
    op.execute(
        """
        CREATE TABLE message_feedback (
          id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
          user_id    uuid NOT NULL,
          rating     varchar(10) NOT NULL CHECK (rating IN ('up','down')),
          comment    text,
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (message_id, user_id)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS message_feedback")
    op.execute("DROP TABLE IF EXISTS conversation_summaries")
    op.execute("ALTER TABLE conversations DROP COLUMN IF EXISTS archived_at")
