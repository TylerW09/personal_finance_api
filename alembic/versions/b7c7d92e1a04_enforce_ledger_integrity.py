"""enforce account ledger invariants

Revision ID: b7c7d92e1a04
Revises: 84d8c61fa3b2
Create Date: 2026-11-14

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7c7d92e1a04"
down_revision: str | Sequence[str] | None = "84d8c61fa3b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_account_ledger_entries_transaction_id",
        "account_ledger_entries",
        ["transaction_id", "id"],
        postgresql_where=sa.text("entry_type = 'transaction'"),
    )

    op.execute(
        """
        CREATE FUNCTION guard_account_balance_update()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.balance IS DISTINCT FROM OLD.balance
               AND pg_trigger_depth() < 2 THEN
                RAISE EXCEPTION
                    'Account balance may only change through ledger postings'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_balance_ledger_guard
        BEFORE UPDATE OF balance ON accounts
        FOR EACH ROW EXECUTE FUNCTION guard_account_balance_update()
        """
    )

    op.execute(
        """
        CREATE FUNCTION guard_account_ledger_insert()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            account_archived_at timestamptz;
            locked_transaction_id integer;
        BEGIN
            -- Keep the shared account-before-transaction lock order for every
            -- ledger insertion, including SQL issued outside the API routes.
            SELECT archived_at INTO account_archived_at
            FROM accounts
            WHERE id = NEW.account_id
            FOR UPDATE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Ledger account does not exist'
                    USING ERRCODE = '23503';
            END IF;

            IF account_archived_at IS NOT NULL THEN
                RAISE EXCEPTION 'Archived accounts cannot receive ledger entries'
                    USING ERRCODE = '23514';
            END IF;

            IF NEW.transaction_id IS NOT NULL THEN
                SELECT id INTO locked_transaction_id
                FROM transactions
                WHERE id = NEW.transaction_id
                  AND account_id = NEW.account_id
                FOR UPDATE;

                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Ledger transaction reference is invalid'
                        USING ERRCODE = '23503';
                END IF;

                IF NEW.entry_type = 'transaction' AND EXISTS (
                    SELECT 1
                    FROM account_ledger_entries AS posting
                    WHERE posting.transaction_id = NEW.transaction_id
                      AND posting.entry_type = 'transaction'
                      AND NOT EXISTS (
                          SELECT 1
                          FROM account_ledger_entries AS reversal
                          WHERE reversal.entry_type = 'reversal'
                            AND reversal.reverses_entry_id = posting.id
                      )
                ) THEN
                    RAISE EXCEPTION
                        'Transaction already has an unreversed ledger posting'
                        USING ERRCODE = '23514';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER account_ledger_entry_insert_guard
        BEFORE INSERT ON account_ledger_entries
        FOR EACH ROW EXECUTE FUNCTION guard_account_ledger_insert()
        """
    )

    op.execute(
        """
        CREATE FUNCTION assert_transaction_ledger_consistency()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            target_transaction_id integer;
            source_transaction RECORD;
            active_posting_count bigint;
            active_posting_total numeric;
            expected_signed_amount numeric;
        BEGIN
            IF TG_TABLE_NAME = 'transactions' THEN
                target_transaction_id := NEW.id;
            ELSE
                target_transaction_id := NEW.transaction_id;
            END IF;

            IF target_transaction_id IS NULL THEN
                RETURN NULL;
            END IF;

            SELECT amount, transaction_type, voided_at
            INTO source_transaction
            FROM transactions
            WHERE id = target_transaction_id;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Ledger transaction does not exist'
                    USING ERRCODE = '23503';
            END IF;

            SELECT COUNT(*), COALESCE(SUM(posting.signed_amount), 0)
            INTO active_posting_count, active_posting_total
            FROM account_ledger_entries AS posting
            WHERE posting.transaction_id = target_transaction_id
              AND posting.entry_type = 'transaction'
              AND NOT EXISTS (
                  SELECT 1
                  FROM account_ledger_entries AS reversal
                  WHERE reversal.entry_type = 'reversal'
                    AND reversal.reverses_entry_id = posting.id
              );

            IF source_transaction.voided_at IS NOT NULL THEN
                IF active_posting_count <> 0 THEN
                    RAISE EXCEPTION
                        'Voided transactions cannot have active ledger postings'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NULL;
            END IF;

            expected_signed_amount := CASE source_transaction.transaction_type
                WHEN 'income' THEN source_transaction.amount
                WHEN 'expense' THEN -source_transaction.amount
            END;

            IF active_posting_count <> 1
               OR active_posting_total <> expected_signed_amount THEN
                RAISE EXCEPTION
                    'Active transaction must have exactly one matching ledger posting'
                    USING ERRCODE = '23514';
            END IF;

            RETURN NULL;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER transaction_ledger_consistency
        AFTER INSERT OR UPDATE ON transactions
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION assert_transaction_ledger_consistency()
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER ledger_transaction_consistency
        AFTER INSERT ON account_ledger_entries
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION assert_transaction_ledger_consistency()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER ledger_transaction_consistency ON account_ledger_entries")
    op.execute("DROP TRIGGER transaction_ledger_consistency ON transactions")
    op.execute("DROP FUNCTION assert_transaction_ledger_consistency()")
    op.execute(
        "DROP TRIGGER account_ledger_entry_insert_guard ON account_ledger_entries"
    )
    op.execute("DROP FUNCTION guard_account_ledger_insert()")
    op.execute("DROP TRIGGER account_balance_ledger_guard ON accounts")
    op.execute("DROP FUNCTION guard_account_balance_update()")
    op.drop_index(
        "ix_account_ledger_entries_transaction_id",
        table_name="account_ledger_entries",
    )
