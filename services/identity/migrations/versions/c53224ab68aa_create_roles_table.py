import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

"""create roles table

Revision ID: c53224ab68aa
Revises: 
Create Date: 2026-11-14 17:24:45.363609

"""
from typing import Sequence, Union

import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c53224ab68aa'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    roles = op.create_table(
        "roles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("role_key", sa.String(50), nullable=False, unique=True),
        sa.Column("role_name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column(
            "is_system_role", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    # Design ke 5 system roles. id aur created_at Postgres khud bharega.
    op.bulk_insert(
        roles,
        [
            {"role_key": "employee", "role_name": "Finance Employee",
             "description": "Ask questions and read authorized finance documents."},
            {"role_key": "finance_support_agent", "role_name": "Finance Support Agent",
             "description": "Answer human escalations."},
            {"role_key": "finance_admin", "role_name": "Finance Administrator",
             "description": "Manage users, roles and settings."},
            {"role_key": "knowledge_admin", "role_name": "Knowledge Administrator",
             "description": "Upload and maintain finance documents."},
            {"role_key": "auditor", "role_name": "Auditor",
             "description": "Read permitted audit and compliance records."},
        ],
    )


def downgrade() -> None:
    op.drop_table("roles")