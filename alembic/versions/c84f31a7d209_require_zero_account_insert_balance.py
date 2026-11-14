"""require ledger-backed initial account balances

Revision ID: c84f31a7d209
Revises: b7c7d92e1a04
Create Date: 2026-11-14

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c84f31a7d209"
down_revision: str | Sequence[str] | None = "b7c7d92e1a04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION guard_account_initial_balance()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.balance <> 0 THEN
                RAISE EXCEPTION
                    'Accounts must be created with zero balance and funded through ledger postings'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_initial_balance_ledger_guard
        BEFORE INSERT ON accounts
        FOR EACH ROW EXECUTE FUNCTION guard_account_initial_balance()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER account_initial_balance_ledger_guard ON accounts")
    op.execute("DROP FUNCTION guard_account_initial_balance()")
