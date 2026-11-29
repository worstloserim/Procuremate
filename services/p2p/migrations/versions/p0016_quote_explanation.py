"""C4: the agent's on-demand explanation of the quote recommendation (owner decisions 29 Nov).

  selections.explanation   jsonb or NULL: {text, source ai|plain, reason, model, input_tokens, output_tokens,
                           facts_sha256, recommended_quote_id, created_at}. One per recommendation; it is advice
                           only and never changes the recommendation.

Upgrade only (owner decision); no data is inserted.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0016"
down_revision: Union[str, Sequence[str], None] = "p0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE selections ADD COLUMN explanation jsonb")


def downgrade() -> None:
    raise RuntimeError("p0016 is upgrade only (owner decision).")
