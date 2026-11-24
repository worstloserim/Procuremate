"""hierarchy (reporting manager, reporting partner) and P2P roles (docs/P2P_DESIGN.md sections 2, 3, 11)

Hierarchy lives only in Identity; other services read it through the Identity API.
New roles: data_admin, procurement, partner.

Revision ID: i0006
Revises: fa2e24b0385f
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "i0006"
down_revision: Union[str, Sequence[str], None] = "fa2e24b0385f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO roles (role_key, role_name, description) VALUES
          ('data_admin',  'Data Administrator',
           'Maintains hierarchy, projects, tasks, budgets, vendors and items.'),
          ('procurement', 'Procurement',
           'Works procurement tickets; adds vendors and item mappings.'),
          ('partner',     'Reporting Partner',
           'Top of the hierarchy; owns projects and approves purchases on them.')
        """
    )
    # Same table, same service: a foreign key here is fine (rule 1 is about other services).
    op.execute(
        """
        ALTER TABLE users
          ADD COLUMN reporting_manager_id uuid
              CONSTRAINT fk_users_reporting_manager REFERENCES users(id) ON DELETE RESTRICT,
          ADD COLUMN reporting_partner_id uuid
              CONSTRAINT fk_users_reporting_partner REFERENCES users(id) ON DELETE RESTRICT,
          ADD CONSTRAINT chk_manager_not_self
              CHECK (reporting_manager_id IS NULL OR reporting_manager_id <> id),
          ADD CONSTRAINT chk_partner_not_self
              CHECK (reporting_partner_id IS NULL OR reporting_partner_id <> id)
        """
    )
    op.execute("CREATE INDEX idx_users_manager ON users (reporting_manager_id)")
    op.execute("CREATE INDEX idx_users_partner ON users (reporting_partner_id)")


def downgrade() -> None:
    op.execute("DROP INDEX idx_users_partner")
    op.execute("DROP INDEX idx_users_manager")
    op.execute(
        """
        ALTER TABLE users
          DROP CONSTRAINT chk_partner_not_self,
          DROP CONSTRAINT chk_manager_not_self,
          DROP COLUMN reporting_partner_id,
          DROP COLUMN reporting_manager_id
        """
    )
    # Only removes a new role if nobody was ever given it (user_roles keeps history).
    op.execute(
        """
        DELETE FROM roles r
        WHERE r.role_key IN ('data_admin', 'procurement', 'partner')
          AND NOT EXISTS (SELECT 1 FROM user_roles ur WHERE ur.role_id = r.id)
        """
    )
