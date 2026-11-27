"""Items that are not in the catalogue: sourcing by procurement (docs/P2P_DESIGN.md section 4, "When the item is
not in the catalogue"; Batch P1.7, owner decisions 25 and 26 Nov).

  requisition_lines  item_id may be NULL; the requester's item name and specification are kept on the line
  requisitions       source: catalogue | non_catalogue
  tickets            two new statuses: awaiting_procurement, awaiting_requester_confirmation
  sourcing           one row per sourcing RT: procurement's updates, wait-until, "Vendor found" or "Not available"
  reminders          new kinds sourcing_check, confirm_reminder, confirm_expiry and a sourcing_id

Nothing is deleted (rule 11). User ids are Identity ids without a foreign key (rule 1).

Revision ID: p0006
Revises: p0005
Create Date: 2026-11-26
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0006"
down_revision: Union[str, Sequence[str], None] = "p0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_STATUSES = ("'new','awaiting_partner_approval','awaiting_vendor_details','in_progress','pending',"
                "'closed','cancelled'")
STATUSES = ("'new','awaiting_procurement','awaiting_requester_confirmation','awaiting_partner_approval',"
            "'awaiting_vendor_details','in_progress','pending','closed','cancelled'")
OLD_KINDS = "'approval_reminder','approval_expiry'"
KINDS = "'approval_reminder','approval_expiry','sourcing_check','confirm_reminder','confirm_expiry'"


def upgrade() -> None:
    op.execute("ALTER TABLE requisition_lines ALTER COLUMN item_id DROP NOT NULL")
    op.execute("ALTER TABLE requisition_lines ADD COLUMN item_name text, ADD COLUMN specification text")
    op.execute("ALTER TABLE requisition_lines ADD CONSTRAINT requisition_lines_item_check "
               "CHECK (item_id IS NOT NULL OR item_name IS NOT NULL)")
    op.execute("ALTER TABLE requisitions ADD COLUMN source text NOT NULL DEFAULT 'catalogue' "
               "CHECK (source IN ('catalogue','non_catalogue'))")

    op.execute("ALTER TABLE tickets DROP CONSTRAINT tickets_status_check")
    op.execute(f"ALTER TABLE tickets ADD CONSTRAINT tickets_status_check CHECK (status IN ({STATUSES}))")
    op.execute("ALTER TABLE ticket_status_history DROP CONSTRAINT ticket_status_history_new_status_check")
    op.execute("ALTER TABLE ticket_status_history ADD CONSTRAINT ticket_status_history_new_status_check "
               f"CHECK (new_status IN ({STATUSES}))")

    op.execute(
        """
        CREATE TABLE sourcing (
          id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          ticket_id           uuid NOT NULL UNIQUE REFERENCES tickets(id),
          requisition_id      uuid NOT NULL REFERENCES requisitions(id),
          status              text NOT NULL DEFAULT 'open'
                              CHECK (status IN ('open','vendor_found','confirmed','not_available','cancelled',
                                                'expired')),
          wait_until          timestamptz,                  -- procurement: "wait 1 week" pauses reminders
          last_update_at      timestamptz NOT NULL DEFAULT now(),   -- last procurement update (note or action)
          last_check_at       timestamptz NOT NULL DEFAULT now(),   -- last daily check by the worker
          agent_alerted_at    timestamptz,                  -- finance agent brought in (once)
          vendor_id           uuid REFERENCES vendors(id),  -- "Vendor found": an active master-data vendor
          item_id             uuid REFERENCES items(id),    -- optional link to a catalogue item
          unit_price          numeric(14,2),                -- GST excluded
          total               numeric(14,2),                -- unit_price x quantity
          lead_time_days      int CHECK (lead_time_days IS NULL OR lead_time_days >= 0),
          found_by            uuid,
          found_at            timestamptz,
          reason              text,                         -- "Not available" reason
          confirm_expires_at  timestamptz,                  -- the requester's 3 days to confirm the cost
          trace_id            uuid REFERENCES decision_traces(id),
          created_at          timestamptz NOT NULL DEFAULT now(),
          closed_at           timestamptz,
          CHECK (status NOT IN ('vendor_found','confirmed') OR
                 (vendor_id IS NOT NULL AND unit_price IS NOT NULL AND total IS NOT NULL)),
          CHECK (status <> 'not_available' OR reason IS NOT NULL)
        )
        """
    )

    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({KINDS}))")
    op.execute("ALTER TABLE reminders ADD COLUMN sourcing_id uuid REFERENCES sourcing(id)")


def downgrade() -> None:
    # Never run without asking the owner (CLAUDE.md working rules). Fails if rows use the new values.
    op.execute("ALTER TABLE reminders DROP COLUMN IF EXISTS sourcing_id")
    op.execute("ALTER TABLE reminders DROP CONSTRAINT reminders_kind_check")
    op.execute(f"ALTER TABLE reminders ADD CONSTRAINT reminders_kind_check CHECK (kind IN ({OLD_KINDS}))")
    op.execute("DROP TABLE IF EXISTS sourcing")
    op.execute("ALTER TABLE ticket_status_history DROP CONSTRAINT ticket_status_history_new_status_check")
    op.execute("ALTER TABLE ticket_status_history ADD CONSTRAINT ticket_status_history_new_status_check "
               f"CHECK (new_status IN ({OLD_STATUSES}))")
    op.execute("ALTER TABLE tickets DROP CONSTRAINT tickets_status_check")
    op.execute(f"ALTER TABLE tickets ADD CONSTRAINT tickets_status_check CHECK (status IN ({OLD_STATUSES}))")
    op.execute("ALTER TABLE requisitions DROP COLUMN IF EXISTS source")
    op.execute("ALTER TABLE requisition_lines DROP CONSTRAINT requisition_lines_item_check")
    op.execute("ALTER TABLE requisition_lines DROP COLUMN IF EXISTS specification, DROP COLUMN IF EXISTS item_name")
    op.execute("ALTER TABLE requisition_lines ALTER COLUMN item_id SET NOT NULL")
