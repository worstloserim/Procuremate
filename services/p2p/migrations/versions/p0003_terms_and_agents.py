"""Master data, part 2: penalty_terms, finance_agents (docs/P2P_DESIGN.md sections 3, 5, 11; Batch P1.3c).

Company details and the mailbox are rows of the existing settings table (keys 'company' and 'mailbox'),
so they need no new table.

penalty_terms: one company default row (vendor_id IS NULL) plus optional per-vendor overrides
(owner decision, 24 Nov). Both percentages are % of the PO value; the per-day rate may not be greater
than the maximum (checked here AND in code, so the API gives a clear 422 first).
finance_agents: Identity user ids only, no foreign key (rule 1); names come from Identity.
Nothing here is deleted (rule 11): overrides become inactive, agents away.

Revision ID: p0003
Revises: p0002
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0003"
down_revision: Union[str, Sequence[str], None] = "p0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE penalty_terms (
          id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          vendor_id            uuid REFERENCES vendors(id),   -- NULL = the company default
          penalty_pct_per_day  numeric(5,2) NOT NULL CHECK (penalty_pct_per_day > 0 AND penalty_pct_per_day <= 100),
          max_penalty_pct      numeric(5,2) NOT NULL CHECK (max_penalty_pct > 0 AND max_penalty_pct <= 100),
          grace_days           int NOT NULL DEFAULT 0 CHECK (grace_days >= 0),
          status               text NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive')),
          created_at           timestamptz NOT NULL DEFAULT now(),
          updated_at           timestamptz NOT NULL DEFAULT now(),
          updated_by           uuid,
          CHECK (penalty_pct_per_day <= max_penalty_pct),
          CHECK (vendor_id IS NOT NULL OR status = 'active')   -- the default is never switched off
        )
        """
    )
    # At most one row per vendor, and at most one default row
    op.execute("CREATE UNIQUE INDEX ux_penalty_terms_vendor ON penalty_terms (vendor_id) WHERE vendor_id IS NOT NULL")
    op.execute("CREATE UNIQUE INDEX ux_penalty_terms_default ON penalty_terms ((true)) WHERE vendor_id IS NULL")

    op.execute(
        """
        CREATE TABLE finance_agents (
          user_id     uuid PRIMARY KEY,                       -- Identity user id, no foreign key
          status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active','away')),
          p2p_skill   boolean NOT NULL DEFAULT true,
          created_at  timestamptz NOT NULL DEFAULT now(),
          updated_at  timestamptz NOT NULL DEFAULT now(),
          updated_by  uuid
        )
        """
    )


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules).
    op.execute("DROP TABLE IF EXISTS finance_agents")
    op.execute("DROP TABLE IF EXISTS penalty_terms")
