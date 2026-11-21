"""escalation offer + handoff on messages; human_agent messages

Revision ID: c0003
Revises: c0002
Create Date: 2026-11-15
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c0003"
down_revision: Union[str, Sequence[str], None] = "c0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE messages DROP CONSTRAINT IF EXISTS messages_role_check")
    op.execute("ALTER TABLE messages ADD CONSTRAINT messages_role_check "
               "CHECK (role IN ('user','assistant','human_agent'))")
    op.execute("ALTER TABLE messages ADD COLUMN escalation_reason varchar(30)")
    op.execute("ALTER TABLE messages ADD COLUMN escalation_expires_at timestamptz")
    op.execute("ALTER TABLE messages ADD COLUMN handoff_id uuid")
    op.execute("ALTER TABLE messages ADD COLUMN handoff_status varchar(20)")
    op.execute("CREATE INDEX idx_messages_request ON messages (request_id)")
    # one human reply per handoff, even if two page loads deliver it at the same moment
    op.execute("CREATE UNIQUE INDEX uq_messages_human_reply ON messages (handoff_id) WHERE role = 'human_agent'")
    op.execute("CREATE INDEX idx_messages_pending_handoff ON messages (conversation_id) "
               "WHERE handoff_status IN ('open','claimed')")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_messages_pending_handoff")
    op.execute("DROP INDEX IF EXISTS uq_messages_human_reply")
    op.execute("DROP INDEX IF EXISTS idx_messages_request")
    op.execute("DELETE FROM messages WHERE role = 'human_agent'")
    for column in ("handoff_status", "handoff_id", "escalation_expires_at", "escalation_reason"):
        op.execute(f"ALTER TABLE messages DROP COLUMN IF EXISTS {column}")
    op.execute("ALTER TABLE messages DROP CONSTRAINT IF EXISTS messages_role_check")
    op.execute("ALTER TABLE messages ADD CONSTRAINT messages_role_check CHECK (role IN ('user','assistant'))")
