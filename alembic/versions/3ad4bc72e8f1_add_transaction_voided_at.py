"""add transaction soft deletion timestamp

Revision ID: 3ad4bc72e8f1
Revises: 5b62a9e1c403
Create Date: 2026-11-14

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "3ad4bc72e8f1"
down_revision: str | Sequence[str] | None = "5b62a9e1c403"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM transactions WHERE voided_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while voided transaction history exists';
            END IF;
        END $$;
        """
    )
    op.drop_column("transactions", "voided_at")
