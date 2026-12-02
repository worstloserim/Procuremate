"""Index for the requester's own purchase steps (owner decisions 2 Dec: reuse an earlier draft, double-order check).

memory.P2PDrafts reads messages by user_id, newest first, where p2p_step is a JSON object (a saved "no open step"
can be SQL NULL or JSON null). Upgrade only; the predicate is the same as the query's, so the planner uses it.

Revision ID: c0006
Revises: c0005
Create Date: 2026-12-02
"""
from alembic import op

revision = "c0006"
down_revision = "c0005"
branch_labels = None
depends_on = None


INDEX_SQL = ("CREATE INDEX IF NOT EXISTS idx_messages_user_p2p ON messages (user_id, created_at DESC) "
             "WHERE jsonb_typeof(p2p_step) = 'object'")


def upgrade() -> None:
    op.execute(INDEX_SQL)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_messages_user_p2p")
