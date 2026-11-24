"""Master data: projects, tasks, budgets, items, vendors, vendor_items, vendor_code_seq
(docs/P2P_DESIGN.md sections 3 and 11; Batch P1.3a).

User ids (partner_user_id, updated_by) are Identity ids with NO foreign key (rule 1).
Nothing here is ever deleted: rows are switched to inactive / closed instead (rule 11).

Revision ID: p0002
Revises: p0001
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0002"
down_revision: Union[str, Sequence[str], None] = "p0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE projects (
          id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          project_code     text NOT NULL UNIQUE,
          name             text NOT NULL,
          partner_user_id  uuid NOT NULL,                -- Identity user id (owner), no foreign key
          status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
          created_at       timestamptz NOT NULL DEFAULT now(),
          updated_at       timestamptz NOT NULL DEFAULT now(),
          updated_by       uuid                          -- Identity user id, no foreign key
        )
        """
    )
    # "My projects" for a partner (section 8)
    op.execute("CREATE INDEX ix_projects_partner ON projects (partner_user_id)")

    # A task code is valid only under its own project (section 3)
    op.execute(
        """
        CREATE TABLE tasks (
          id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          project_id  uuid NOT NULL REFERENCES projects(id),
          task_code   text NOT NULL,
          name        text NOT NULL,
          status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
          created_at  timestamptz NOT NULL DEFAULT now(),
          updated_at  timestamptz NOT NULL DEFAULT now(),
          updated_by  uuid,
          UNIQUE (project_id, task_code)
        )
        """
    )

    # One row per project. available = amount - spent - committed (computed, never stored).
    # "amount >= spent + committed" is checked in code under a row lock (FOR UPDATE), not here:
    # later stages (PO, re-approval) need their own exception handling, not a database error.
    op.execute(
        """
        CREATE TABLE budgets (
          project_id  uuid PRIMARY KEY REFERENCES projects(id),
          amount      numeric(14,2) NOT NULL DEFAULT 0,
          spent       numeric(14,2) NOT NULL DEFAULT 0,
          committed   numeric(14,2) NOT NULL DEFAULT 0,
          created_at  timestamptz NOT NULL DEFAULT now(),
          updated_at  timestamptz NOT NULL DEFAULT now(),
          updated_by  uuid,
          CHECK (amount >= 0 AND spent >= 0 AND committed >= 0)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE items (
          id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          item_code    text NOT NULL UNIQUE,
          name         text NOT NULL,
          description  text,
          unit         text NOT NULL DEFAULT 'each',
          category     text,
          item_type    text NOT NULL CHECK (item_type IN ('goods','repair_service')),
          status       text NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive')),
          created_at   timestamptz NOT NULL DEFAULT now(),
          updated_at   timestamptz NOT NULL DEFAULT now(),
          updated_by   uuid
        )
        """
    )

    # No bank columns: bank details live only in the secure finance system (sections 3 and 12).
    op.execute(
        """
        CREATE TABLE vendors (
          id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          vendor_code         text NOT NULL UNIQUE,
          name                text NOT NULL,
          contact_person      text,
          quote_email         text,
          accounts_email      text,
          phone               text,
          gstin               text,
          pan                 text,
          address             text,
          payment_terms_days  int CHECK (payment_terms_days IS NULL OR payment_terms_days >= 0),
          status              text NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive')),
          rating              numeric(2,1) CHECK (rating IS NULL OR rating BETWEEN 0 AND 5),
          created_at          timestamptz NOT NULL DEFAULT now(),
          updated_at          timestamptz NOT NULL DEFAULT now(),
          updated_by          uuid
        )
        """
    )
    # GSTIN unique when given; PAN is not unique (owner decision, 24 Nov)
    op.execute("CREATE UNIQUE INDEX ux_vendors_gstin ON vendors (gstin) WHERE gstin IS NOT NULL")
    # Blank vendor_code becomes V0001, V0002 ... (safe when two people save at once)
    op.execute("CREATE SEQUENCE vendor_code_seq START 1 MINVALUE 1 NO CYCLE")

    op.execute(
        """
        CREATE TABLE vendor_items (
          vendor_id         uuid NOT NULL REFERENCES vendors(id),
          item_id           uuid NOT NULL REFERENCES items(id),
          latest_price      numeric(14,2) NOT NULL CHECK (latest_price >= 0),
          lead_time_days    int CHECK (lead_time_days IS NULL OR lead_time_days >= 0),
          warranty          text,
          status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive')),
          price_updated_at  timestamptz NOT NULL DEFAULT now(),
          created_at        timestamptz NOT NULL DEFAULT now(),
          updated_at        timestamptz NOT NULL DEFAULT now(),
          updated_by        uuid,
          PRIMARY KEY (vendor_id, item_id)
        )
        """
    )
    # "vendors of this item" for the estimate (stage 1)
    op.execute("CREATE INDEX ix_vendor_items_item ON vendor_items (item_id)")


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules).
    op.execute("DROP TABLE IF EXISTS vendor_items")
    op.execute("DROP SEQUENCE IF EXISTS vendor_code_seq")
    op.execute("DROP TABLE IF EXISTS vendors")
    op.execute("DROP TABLE IF EXISTS items")
    op.execute("DROP TABLE IF EXISTS budgets")
    op.execute("DROP TABLE IF EXISTS tasks")
    op.execute("DROP TABLE IF EXISTS projects")
