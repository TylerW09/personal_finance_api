"""add append-only account ledger

Revision ID: 5b62a9e1c403
Revises: 89d231c816b8
Create Date: 2026-11-13

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "5b62a9e1c403"
down_revision: str | Sequence[str] | None = "89d231c816b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_transactions_id_account_id",
        "transactions",
        ["id", "account_id"],
    )

    op.create_table(
        "account_ledger_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column("signed_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("transaction_id", sa.Integer(), nullable=True),
        sa.Column("reverses_entry_id", sa.Integer(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "entry_type IN ('opening_balance', 'migration_adjustment', "
            "'transaction', 'balance_adjustment', 'reversal')",
            name="check_account_ledger_entry_type",
        ),
        sa.CheckConstraint(
            "(entry_type = 'transaction' AND transaction_id IS NOT NULL "
            "AND reverses_entry_id IS NULL) OR "
            "(entry_type = 'reversal' AND reverses_entry_id IS NOT NULL) OR "
            "(entry_type IN ('opening_balance', 'migration_adjustment', "
            "'balance_adjustment') AND transaction_id IS NULL "
            "AND reverses_entry_id IS NULL)",
            name="check_account_ledger_entry_references",
        ),
        sa.CheckConstraint(
            "(entry_type = 'opening_balance' AND signed_amount >= 0) OR "
            "entry_type = 'reversal' OR signed_amount <> 0",
            name="check_account_ledger_entry_amount",
        ),
        sa.CheckConstraint(
            "entry_type <> 'balance_adjustment' OR description IS NOT NULL",
            name="check_account_ledger_adjustment_description",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_account_ledger_entries_account",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id", "account_id"],
            ["transactions.id", "transactions.account_id"],
            name="fk_account_ledger_entries_transaction_account",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reverses_entry_id", "account_id"],
            ["account_ledger_entries.id", "account_ledger_entries.account_id"],
            name="fk_account_ledger_entries_reversal_account",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_account_ledger_entries_created_by_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "id", "account_id", name="uq_account_ledger_entries_id_account_id"
        ),
        sa.UniqueConstraint(
            "reverses_entry_id",
            name="uq_account_ledger_entries_reversal_target",
        ),
    )

    op.create_index(
        "ix_account_ledger_entries_account_id",
        "account_ledger_entries",
        ["account_id"],
    )
    op.create_index(
        "uq_account_ledger_entries_opening_account",
        "account_ledger_entries",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("entry_type = 'opening_balance'"),
    )
    op.create_index(
        "uq_account_ledger_entries_migration_account",
        "account_ledger_entries",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("entry_type = 'migration_adjustment'"),
    )

    op.execute(
        """
        INSERT INTO account_ledger_entries
            (account_id, entry_type, signed_amount, transaction_id, created_at)
        SELECT account_id,
               'transaction',
               CASE transaction_type
                   WHEN 'income' THEN amount
                   WHEN 'expense' THEN -amount
               END,
               id,
               created_at
        FROM transactions
        """
    )
    op.execute(
        """
        WITH transaction_totals AS (
            SELECT account_id, SUM(signed_amount) AS total
            FROM account_ledger_entries
            WHERE entry_type = 'transaction'
            GROUP BY account_id
        )
        INSERT INTO account_ledger_entries
            (account_id, entry_type, signed_amount, description)
        SELECT account.id,
               'migration_adjustment',
               account.balance - COALESCE(transaction_totals.total, 0),
               'Balance residual recorded during ledger migration'
        FROM accounts AS account
        LEFT JOIN transaction_totals
            ON transaction_totals.account_id = account.id
        WHERE account.balance - COALESCE(transaction_totals.total, 0) <> 0
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM accounts AS account
                LEFT JOIN (
                    SELECT account_id, SUM(signed_amount) AS total
                    FROM account_ledger_entries
                    GROUP BY account_id
                ) AS ledger
                    ON ledger.account_id = account.id
                WHERE account.balance <> COALESCE(ledger.total, 0)
            ) THEN
                RAISE EXCEPTION
                    'Account ledger backfill does not reconcile with cached balances';
            END IF;
        END
        $$;
        """
    )

    op.execute(
        """
        CREATE FUNCTION validate_account_ledger_entry()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            original RECORD;
            source_transaction RECORD;
        BEGIN
            IF NEW.entry_type = 'transaction' THEN
                SELECT * INTO source_transaction
                FROM transactions
                WHERE id = NEW.transaction_id
                  AND account_id = NEW.account_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Ledger transaction reference is invalid';
                END IF;
                IF NEW.signed_amount <> (
                    CASE source_transaction.transaction_type
                        WHEN 'income' THEN source_transaction.amount
                        WHEN 'expense' THEN -source_transaction.amount
                    END
                ) THEN
                    RAISE EXCEPTION
                        'Transaction ledger amount must match transaction type and amount';
                END IF;
            ELSIF NEW.entry_type = 'reversal' THEN
                SELECT * INTO original
                FROM account_ledger_entries
                WHERE id = NEW.reverses_entry_id
                  AND account_id = NEW.account_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Reversal target must belong to the same account';
                END IF;
                IF original.entry_type = 'reversal' THEN
                    RAISE EXCEPTION 'A reversal cannot reverse another reversal';
                END IF;
                IF NEW.signed_amount <> -original.signed_amount THEN
                    RAISE EXCEPTION
                        'Reversal amount must be the exact negative of its target';
                END IF;
                IF NEW.transaction_id IS DISTINCT FROM original.transaction_id THEN
                    RAISE EXCEPTION
                        'Reversal transaction reference must match its target';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_ledger_entry_validate
        BEFORE INSERT ON account_ledger_entries
        FOR EACH ROW EXECUTE FUNCTION validate_account_ledger_entry()
        """
    )
    op.execute(
        """
        CREATE FUNCTION reject_account_ledger_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'Account ledger entries are append-only';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_ledger_entry_immutable
        BEFORE UPDATE OR DELETE ON account_ledger_entries
        FOR EACH ROW EXECUTE FUNCTION reject_account_ledger_mutation()
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_ledger_entry_no_truncate
        BEFORE TRUNCATE ON account_ledger_entries
        FOR EACH STATEMENT EXECUTE FUNCTION reject_account_ledger_mutation()
        """
    )
    op.execute(
        """
        CREATE FUNCTION apply_account_ledger_balance()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            UPDATE accounts
            SET balance = balance + NEW.signed_amount
            WHERE id = NEW.account_id;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_ledger_entry_apply_balance
        AFTER INSERT ON account_ledger_entries
        FOR EACH ROW EXECUTE FUNCTION apply_account_ledger_balance()
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM account_ledger_entries) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while account ledger history is populated';
            END IF;
        END
        $$;
        """
    )

    op.execute(
        "DROP TRIGGER account_ledger_entry_apply_balance "
        "ON account_ledger_entries"
    )
    op.execute(
        "DROP TRIGGER account_ledger_entry_no_truncate "
        "ON account_ledger_entries"
    )
    op.execute(
        "DROP TRIGGER account_ledger_entry_immutable "
        "ON account_ledger_entries"
    )
    op.execute(
        "DROP TRIGGER account_ledger_entry_validate "
        "ON account_ledger_entries"
    )
    op.execute("DROP FUNCTION apply_account_ledger_balance()")
    op.execute("DROP FUNCTION reject_account_ledger_mutation()")
    op.execute("DROP FUNCTION validate_account_ledger_entry()")
    op.drop_index(
        "uq_account_ledger_entries_migration_account",
        table_name="account_ledger_entries",
    )
    op.drop_index(
        "uq_account_ledger_entries_opening_account",
        table_name="account_ledger_entries",
    )
    op.drop_index(
        "ix_account_ledger_entries_account_id",
        table_name="account_ledger_entries",
    )
    op.drop_table("account_ledger_entries")
    op.drop_constraint(
        "uq_transactions_id_account_id",
        "transactions",
        type_="unique",
    )
