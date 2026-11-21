"""create user_roles table

Revision ID: 6c7acb0e963b
Revises: 76e9b33d5f97
Create Date: 2026-11-14 17:34:17.903904

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6c7acb0e963b'
down_revision: Union[str, Sequence[str], None] = '76e9b33d5f97'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_roles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "role_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("roles.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "scope_type", sa.String(20), nullable=False, server_default=sa.text("'global'")
        ),
        sa.Column("scope_department", sa.String(100)),
        sa.Column(
            "assigned_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "assigned_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True)),
        sa.Column("revoked_at", sa.TIMESTAMP(timezone=True)),
        sa.CheckConstraint("scope_type IN ('global', 'department')", name="chk_scope_type"),
        sa.CheckConstraint(
            "(scope_type = 'global' AND scope_department IS NULL) OR "
            "(scope_type = 'department' AND scope_department IS NOT NULL)",
            name="chk_scope_match",
        ),
        sa.CheckConstraint(
            "expires_at IS NULL OR expires_at > assigned_at", name="chk_role_expiry"
        ),
        sa.CheckConstraint(
            "revoked_at IS NULL OR revoked_at >= assigned_at", name="chk_role_revocation"
        ),
    )
    op.create_index(
        "uq_user_roles_active",
        "user_roles",
        ["user_id", "role_id", "scope_type", sa.text("COALESCE(scope_department, '')")],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("idx_user_roles_user", "user_roles", ["user_id"])


def downgrade() -> None:
    op.drop_index("idx_user_roles_user", table_name="user_roles")
    op.drop_index("uq_user_roles_active", table_name="user_roles")
    op.drop_table("user_roles")