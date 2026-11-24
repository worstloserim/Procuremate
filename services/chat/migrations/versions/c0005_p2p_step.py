"""messages.p2p_step: which purchase question the bot asked last (Batch P1.5, docs/P2P_DESIGN.md section 10)

The purchase itself lives in P2P (requisitions). This column only remembers, on the assistant message, the
open step of the chat dialog (need_details, choose_item, need_codes, need_confirm), the slots collected so far,
the item choices shown and the reply buttons (actions). The next message in the chat reads it.
It follows the message retention (DESIGN.md section 10); no new delete rule.

Revision ID: c0005
Revises: c0004
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c0005"
down_revision: Union[str, Sequence[str], None] = "c0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE messages ADD COLUMN p2p_step jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE messages DROP COLUMN IF EXISTS p2p_step")
