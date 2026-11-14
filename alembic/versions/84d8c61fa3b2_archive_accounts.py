"""add account archival timestamp

Revision ID: 84d8c61fa3b2
Revises: 3ad4bc72e8f1
Create Date: 2026-11-14

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "84d8c61fa3b2"
down_revision: str | Sequence[str] | None = "3ad4bc72e8f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM accounts WHERE archived_at IS NOT NULL) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while archived account history exists';
            END IF;
        END $$;
        """
    )
    op.drop_column("accounts", "archived_at")
