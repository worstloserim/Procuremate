"""llm_usage: exact tokens and cost of every model call, and tokens saved by the answer cache

Revision ID: c0004
Revises: c0003
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c0004"
down_revision: Union[str, Sequence[str], None] = "c0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE llm_usage (
            id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            created_at           timestamptz NOT NULL DEFAULT now(),
            request_id           text,
            user_id              uuid,
            role                 text,
            service              varchar(30)  NOT NULL,
            step                 varchar(40)  NOT NULL,
            provider             varchar(20)  NOT NULL,
            model                varchar(100) NOT NULL,
            prompt_tokens        integer,
            completion_tokens    integer,
            total_tokens         integer,
            cached_prompt_tokens integer,
            success              boolean NOT NULL,
            latency_ms           integer,
            cost_inr             numeric(14, 6),
            tokens_saved         integer,
            cost_saved_inr       numeric(14, 6)
        )
    """)
    op.execute("CREATE INDEX idx_llm_usage_created ON llm_usage (created_at)")
    op.execute("CREATE INDEX idx_llm_usage_request ON llm_usage (request_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS llm_usage")
