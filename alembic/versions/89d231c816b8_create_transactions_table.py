"""create transactions table

Revision ID: 89d231c816b8
Revises: 4fd2ca6c5381
Create Date: 2026-11-04 18:02:14.286106
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '89d231c816b8'
down_revision: Union[str, Sequence[str], None] = '4fd2ca6c5381'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'transactions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('account_id', sa.Integer(), nullable=False),
        sa.Column('amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('transaction_type', sa.String(), nullable=False),
        sa.Column('description', sa.String(), nullable=False),
        sa.Column('category', sa.String(), nullable=False),
        sa.Column('transaction_date', sa.Date(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('now()'),
            nullable=False
        ),
        sa.CheckConstraint(
            "transaction_type IN ('income', 'expense')",
            name='check_transaction_type'
        ),
        sa.CheckConstraint(
            'amount > 0',
            name='check_transaction_amount_positive'
        ),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id']),
        sa.PrimaryKeyConstraint('id')
    )

    op.create_index(
        'ix_transactions_account_id',
        'transactions',
        ['account_id']
    )


def downgrade() -> None:
    op.drop_index(
        'ix_transactions_account_id',
        table_name='transactions'
    )
    op.drop_table('transactions')