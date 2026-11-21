
"""create users table

Revision ID: 76e9b33d5f97
Revises: c53224ab68aa
Create Date: 2026-11-14 17:30:38.716218

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '76e9b33d5f97'
down_revision: Union[str, Sequence[str], None] = 'c53224ab68aa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("employee_code", sa.String(50), unique=True),
        sa.Column("full_name", sa.String(150), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("department", sa.String(100)),
        sa.Column("job_title", sa.String(100)),
        sa.Column("password_hash", sa.Text()),
        sa.Column(
            "identity_provider", sa.String(50), nullable=False, server_default=sa.text("'local'")
        ),
        sa.Column("external_subject", sa.String(255)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "failed_login_count", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("locked_until", sa.TIMESTAMP(timezone=True)),
        sa.Column("last_login_at", sa.TIMESTAMP(timezone=True)),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.UniqueConstraint("identity_provider", "external_subject", name="uq_users_identity"),
    )
    op.create_index("uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True)
    op.create_index("idx_users_department", "users", ["department"])


def downgrade() -> None:
    # Ulta order: pehle indexes, phir table
    op.drop_index("idx_users_department", table_name="users")
    op.drop_index("uq_users_email_lower", table_name="users")
    op.drop_table("users")
