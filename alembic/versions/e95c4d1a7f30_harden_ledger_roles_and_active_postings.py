"""harden ledger roles and active transaction posting serialization

Revision ID: e95c4d1a7f30
Revises: c84f31a7d209
Create Date: 2026-11-16
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e95c4d1a7f30"
down_revision: str | Sequence[str] | None = "c84f31a7d209"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEDGER_OWNER = "personal_finance_ledger_owner"
MIGRATOR = "personal_finance_migrator"
APP_ROLE = "personal_finance_app"


def _schema_name() -> str:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("Ledger hardening requires PostgreSQL")
    version = bind.execute(sa.text("SHOW server_version_num")).scalar_one()
    if int(version) < 160000:
        raise RuntimeError("Ledger hardening requires PostgreSQL 16 or newer")
    return bind.execute(sa.text("SELECT current_schema()")).scalar_one()


def _q(name: str) -> str:
    return op.get_bind().dialect.identifier_preparer.quote(name)


def _transaction_account_fk_name(schema: str) -> str:
    name = (
        op.get_bind()
        .execute(
            sa.text(
                """
            SELECT constraint_row.conname
            FROM pg_constraint AS constraint_row
            WHERE constraint_row.contype = 'f'
              AND constraint_row.conrelid = to_regclass(:transactions_table)
              AND constraint_row.confrelid = to_regclass(:accounts_table)
              AND constraint_row.conkey = ARRAY[
                  (SELECT attribute.attnum
                   FROM pg_attribute AS attribute
                   WHERE attribute.attrelid = constraint_row.conrelid
                     AND attribute.attname = 'account_id'
                     AND NOT attribute.attisdropped)
              ]::smallint[]
            """
            ),
            {
                "transactions_table": f"{_q(schema)}.transactions",
                "accounts_table": f"{_q(schema)}.accounts",
            },
        )
        .scalar_one_or_none()
    )
    if name is None:
        raise RuntimeError("Could not identify the transactions.account_id foreign key")
    return name


def upgrade() -> None:
    schema = _schema_name()
    qschema = _q(schema)
    qowner = _q(LEDGER_OWNER)
    qmigrator = _q(MIGRATOR)
    qapp = _q(APP_ROLE)

    # Defer the transaction-to-account FK so INSERT does not take an implicit
    # account key-share lock before the posting-slot serialization point.
    transaction_account_fk = _transaction_account_fk_name(schema)
    op.drop_constraint(
        transaction_account_fk,
        "transactions",
        schema=schema,
        type_="foreignkey",
    )
    op.create_foreign_key(
        transaction_account_fk,
        "transactions",
        "accounts",
        ["account_id"],
        ["id"],
        source_schema=schema,
        referent_schema=schema,
        deferrable=True,
        initially="DEFERRED",
    )

    op.create_unique_constraint(
        "uq_account_ledger_entries_id_account_transaction",
        "account_ledger_entries",
        ["id", "account_id", "transaction_id"],
    )
    op.create_table(
        "active_transaction_postings",
        sa.Column("transaction_id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        # NULL exists only inside the posting INSERT statement. A deferred
        # constraint trigger rejects a transaction that commits it unassigned.
        sa.Column("ledger_entry_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint(
            "transaction_id", name="pk_active_transaction_postings"
        ),
        sa.UniqueConstraint(
            "ledger_entry_id", name="uq_active_transaction_postings_ledger_entry"
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id", "account_id"],
            [f"{schema}.transactions.id", f"{schema}.transactions.account_id"],
            name="fk_active_postings_transaction_account",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["ledger_entry_id", "account_id", "transaction_id"],
            [
                f"{schema}.account_ledger_entries.id",
                f"{schema}.account_ledger_entries.account_id",
                f"{schema}.account_ledger_entries.transaction_id",
            ],
            name="fk_active_postings_ledger_account_transaction",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        schema=schema,
    )

    # Existing accounts receive a zero-valued opening entry. Disable only the
    # archived-account posting guard for this inert backfill, within the same
    # migration transaction and under the table lock acquired by ALTER TABLE.
    op.execute(
        f"ALTER TABLE {qschema}.account_ledger_entries "
        "DISABLE TRIGGER account_ledger_entry_insert_guard"
    )
    op.execute(
        sa.text(
            f"""
            INSERT INTO {qschema}.account_ledger_entries
                (account_id, entry_type, signed_amount, description)
            SELECT account.id, 'opening_balance', 0,
                   'Opening balance invariant backfill'
            FROM {qschema}.accounts AS account
            WHERE NOT EXISTS (
                SELECT 1 FROM {qschema}.account_ledger_entries AS opening
                WHERE opening.account_id = account.id
                  AND opening.entry_type = 'opening_balance'
            )
            """
        )
    )
    # The prior revision's deferred ledger checks may have queued events in
    # Alembic's outer migration transaction. Flush both those and the inert
    # backfill checks before PostgreSQL permits ALTER TABLE ENABLE TRIGGER.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute(
        f"ALTER TABLE {qschema}.account_ledger_entries "
        "ENABLE TRIGGER account_ledger_entry_insert_guard"
    )

    duplicate_active = (
        op.get_bind()
        .execute(
            sa.text(
                f"""
            SELECT transaction_id
            FROM {qschema}.account_ledger_entries AS posting
            WHERE posting.entry_type = 'transaction'
              AND NOT EXISTS (
                  SELECT 1 FROM {qschema}.account_ledger_entries AS reversal
                  WHERE reversal.entry_type = 'reversal'
                    AND reversal.reverses_entry_id = posting.id
              )
            GROUP BY transaction_id
            HAVING count(*) > 1
            LIMIT 1
            """
            )
        )
        .scalar_one_or_none()
    )
    if duplicate_active is not None:
        raise RuntimeError(
            "Cannot build active posting slots: transaction "
            f"{duplicate_active} has multiple unreversed postings"
        )

    op.execute(
        sa.text(
            f"""
            INSERT INTO {qschema}.active_transaction_postings
                (transaction_id, account_id, ledger_entry_id)
            SELECT posting.transaction_id, posting.account_id, posting.id
            FROM {qschema}.account_ledger_entries AS posting
            JOIN {qschema}.transactions AS transaction_row
              ON transaction_row.id = posting.transaction_id
             AND transaction_row.account_id = posting.account_id
            WHERE posting.entry_type = 'transaction'
              AND transaction_row.voided_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM {qschema}.account_ledger_entries AS reversal
                  WHERE reversal.entry_type = 'reversal'
                    AND reversal.reverses_entry_id = posting.id
              )
            """
        )
    )
    mismatch = (
        op.get_bind()
        .execute(
            sa.text(
                f"""
            SELECT account.id
            FROM {qschema}.accounts AS account
            LEFT JOIN (
                SELECT account_id, sum(signed_amount) AS total
                FROM {qschema}.account_ledger_entries GROUP BY account_id
            ) AS ledger ON ledger.account_id = account.id
            WHERE account.balance <> coalesce(ledger.total, 0)
            LIMIT 1
            """
            )
        )
        .scalar_one_or_none()
    )
    if mismatch is not None:
        raise RuntimeError(
            f"Cached account balance does not reconcile after backfill: {mismatch}"
        )

    # Runtime permissions are column-scoped for writes. In particular, the
    # application role cannot supply or update Account.balance.
    op.execute(
        f"REVOKE ALL ON TABLE {qschema}.users, {qschema}.accounts, "
        f"{qschema}.transactions, {qschema}.account_ledger_entries, "
        f"{qschema}.active_transaction_postings FROM {qapp}"
    )
    for table, columns in {
        "users": (
            "id",
            "email",
            "hashed_password",
            "first_name",
            "last_name",
            "created_at",
        ),
        "accounts": (
            "id",
            "user_id",
            "account_name",
            "account_type",
            "balance",
            "currency",
            "created_at",
            "archived_at",
        ),
        "transactions": (
            "id",
            "account_id",
            "amount",
            "transaction_type",
            "description",
            "category",
            "transaction_date",
            "created_at",
            "voided_at",
        ),
        "account_ledger_entries": (
            "id",
            "account_id",
            "entry_type",
            "signed_amount",
            "transaction_id",
            "reverses_entry_id",
            "created_by_user_id",
            "description",
            "created_at",
        ),
    }.items():
        column_list = ", ".join(_q(column) for column in columns)
        op.execute(
            f"REVOKE INSERT ({column_list}), UPDATE ({column_list}) "
            f"ON {qschema}.{_q(table)} FROM {qapp}"
        )
    op.execute(
        f"GRANT SELECT ON TABLE {qschema}.users, {qschema}.accounts, "
        f"{qschema}.transactions, {qschema}.account_ledger_entries TO {qapp}"
    )
    op.execute(
        f"GRANT INSERT (email, hashed_password, first_name, last_name) "
        f"ON {qschema}.users TO {qapp}"
    )
    op.execute(
        f"GRANT INSERT (user_id, account_name, account_type, currency) "
        f"ON {qschema}.accounts TO {qapp}"
    )
    op.execute(
        f"GRANT UPDATE (account_name, account_type, currency, archived_at) "
        f"ON {qschema}.accounts TO {qapp}"
    )
    op.execute(
        f"GRANT INSERT (account_id, amount, transaction_type, description, "
        f"category, transaction_date) ON {qschema}.transactions TO {qapp}"
    )
    op.execute(
        f"GRANT UPDATE (amount, transaction_type, description, category, "
        f"transaction_date, voided_at) ON {qschema}.transactions TO {qapp}"
    )
    op.execute(
        f"GRANT INSERT (account_id, entry_type, signed_amount, transaction_id, "
        f"reverses_entry_id, created_by_user_id, description) "
        f"ON {qschema}.account_ledger_entries TO {qapp}"
    )
    for table in ("users", "accounts", "transactions", "account_ledger_entries"):
        sequence = f"{qschema}.{_q(f'{table}_id_seq')}"
        op.execute(f"REVOKE ALL ON SEQUENCE {sequence} FROM {qapp}")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {sequence} TO {qapp}")

    op.execute(f"GRANT SELECT (id, archived_at) ON {qschema}.accounts TO {qowner}")
    op.execute(f"GRANT SELECT (balance) ON {qschema}.accounts TO {qowner}")
    op.execute(f"GRANT UPDATE (balance) ON {qschema}.accounts TO {qowner}")
    op.execute(
        f"GRANT SELECT (id, account_id, amount, transaction_type, voided_at) "
        f"ON {qschema}.transactions TO {qowner}"
    )
    op.execute(f"GRANT UPDATE (description) ON {qschema}.transactions TO {qowner}")
    op.execute(f"GRANT SELECT ON {qschema}.account_ledger_entries TO {qowner}")
    op.execute(
        f"GRANT SELECT, INSERT, DELETE ON {qschema}.active_transaction_postings "
        f"TO {qowner}"
    )
    op.execute(
        f"GRANT UPDATE (ledger_entry_id) ON "
        f"{qschema}.active_transaction_postings TO {qowner}"
    )

    # Security-definer helpers are created while SET ROLE is active, so their
    # owner is the non-login ledger role, never the migration login.
    op.execute(f"SET ROLE {qowner}")
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.guard_account_balance_write()
        RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER AS $function$
        BEGIN
            IF NEW.balance IS DISTINCT FROM OLD.balance
               AND current_user <> '{LEDGER_OWNER}' THEN
                RAISE EXCEPTION 'Account balance may only change through ledger postings'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.apply_account_ledger_balance_secure()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        BEGIN
            UPDATE {qschema}.accounts
            SET balance = balance + NEW.signed_amount
            WHERE id = NEW.account_id;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.guard_account_ledger_insert_secure()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        DECLARE
            account_archived_at timestamptz;
            locked_transaction_id integer;
            affected_slots integer;
        BEGIN
            -- The slot uniqueness check is deliberately first. A competing
            -- posting waits here before either session takes the account lock.
            IF NEW.entry_type = 'transaction' THEN
                INSERT INTO {qschema}.active_transaction_postings
                    (transaction_id, account_id, ledger_entry_id)
                VALUES (NEW.transaction_id, NEW.account_id, NULL);
            ELSIF NEW.entry_type = 'reversal'
                  AND NEW.transaction_id IS NOT NULL THEN
                DELETE FROM {qschema}.active_transaction_postings
                WHERE transaction_id = NEW.transaction_id
                  AND account_id = NEW.account_id
                  AND ledger_entry_id = NEW.reverses_entry_id;
                GET DIAGNOSTICS affected_slots = ROW_COUNT;
                IF affected_slots <> 1 THEN
                    RAISE EXCEPTION 'Transaction reversal has no active posting slot'
                        USING ERRCODE = '23514';
                END IF;
            END IF;

            SELECT archived_at INTO account_archived_at
            FROM {qschema}.accounts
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
                FROM {qschema}.transactions
                WHERE id = NEW.transaction_id
                  AND account_id = NEW.account_id
                FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Ledger transaction reference is invalid'
                        USING ERRCODE = '23503';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.assign_active_transaction_posting()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        DECLARE
            assigned_rows integer;
        BEGIN
            IF NEW.entry_type = 'transaction' THEN
                UPDATE {qschema}.active_transaction_postings
                SET ledger_entry_id = NEW.id
                WHERE transaction_id = NEW.transaction_id
                  AND account_id = NEW.account_id
                  AND ledger_entry_id IS NULL;
                GET DIAGNOSTICS assigned_rows = ROW_COUNT;
                IF assigned_rows <> 1 THEN
                    RAISE EXCEPTION 'Could not assign active transaction posting slot'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.lock_active_transaction_posting(
            target_transaction_id integer
        ) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        BEGIN
            PERFORM 1
            FROM {qschema}.active_transaction_postings
            WHERE transaction_id = target_transaction_id
            FOR UPDATE;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.assert_financial_integrity()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        DECLARE
            target_account_id integer;
            target_transaction_id integer;
            source_transaction RECORD;
            active_posting_id integer;
            active_posting_count bigint;
            active_posting_total numeric;
            active_slot_count bigint;
            opening_count bigint;
            historical_posting_count bigint;
            historical_reversal_count bigint;
            expected_signed_amount numeric;
        BEGIN
            IF TG_TABLE_NAME = 'accounts' THEN
                target_account_id := NEW.id;
            ELSIF TG_TABLE_NAME = 'active_transaction_postings' THEN
                target_transaction_id := COALESCE(NEW.transaction_id, OLD.transaction_id);
            ELSIF TG_TABLE_NAME = 'transactions' THEN
                target_transaction_id := NEW.id;
                target_account_id := NEW.account_id;
            ELSE
                target_transaction_id := NEW.transaction_id;
                target_account_id := NEW.account_id;
            END IF;

            IF target_account_id IS NOT NULL THEN
                SELECT count(*) INTO opening_count
                FROM {qschema}.account_ledger_entries
                WHERE account_id = target_account_id
                  AND entry_type = 'opening_balance';
                IF opening_count <> 1 THEN
                    RAISE EXCEPTION 'Every account must have exactly one opening entry'
                        USING ERRCODE = '23514';
                END IF;
            END IF;

            IF target_transaction_id IS NULL THEN
                RETURN NULL;
            END IF;

            SELECT amount, transaction_type, voided_at, account_id
            INTO source_transaction
            FROM {qschema}.transactions
            WHERE id = target_transaction_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Ledger transaction does not exist'
                    USING ERRCODE = '23503';
            END IF;

            SELECT count(*), coalesce(sum(posting.signed_amount), 0),
                   max(posting.id)
            INTO active_posting_count, active_posting_total, active_posting_id
            FROM {qschema}.account_ledger_entries AS posting
            WHERE posting.transaction_id = target_transaction_id
              AND posting.entry_type = 'transaction'
              AND NOT EXISTS (
                  SELECT 1 FROM {qschema}.account_ledger_entries AS reversal
                  WHERE reversal.entry_type = 'reversal'
                    AND reversal.reverses_entry_id = posting.id
              );

            SELECT count(*) INTO historical_posting_count
            FROM {qschema}.account_ledger_entries
            WHERE transaction_id = target_transaction_id
              AND entry_type = 'transaction';
            SELECT count(*) INTO historical_reversal_count
            FROM {qschema}.account_ledger_entries
            WHERE transaction_id = target_transaction_id
              AND entry_type = 'reversal';

            SELECT count(*) INTO active_slot_count
            FROM {qschema}.active_transaction_postings AS slot
            WHERE slot.transaction_id = target_transaction_id
              AND slot.account_id = source_transaction.account_id
              AND slot.ledger_entry_id = active_posting_id;

            IF source_transaction.voided_at IS NOT NULL THEN
                IF historical_posting_count = 0
                   OR historical_reversal_count <> historical_posting_count
                   OR active_posting_count <> 0 OR EXISTS (
                    SELECT 1 FROM {qschema}.active_transaction_postings
                    WHERE transaction_id = target_transaction_id
                ) THEN
                    RAISE EXCEPTION
                        'Voided transactions require original and reversed posting history'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NULL;
            END IF;

            expected_signed_amount := CASE source_transaction.transaction_type
                WHEN 'income' THEN source_transaction.amount
                WHEN 'expense' THEN -source_transaction.amount
            END;
            IF active_posting_count <> 1
               OR active_slot_count <> 1
               OR active_posting_total <> expected_signed_amount THEN
                RAISE EXCEPTION
                    'Active transaction must have one matching ledger posting and slot'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.assert_active_slot_assigned()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM {qschema}.active_transaction_postings
                WHERE transaction_id = COALESCE(NEW.transaction_id, OLD.transaction_id)
                  AND ledger_entry_id IS NULL
            ) THEN
                RAISE EXCEPTION 'Active posting slot was not assigned before commit'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {qschema}.assert_account_opening_entry()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $function$
        DECLARE
            target_account_id integer;
            opening_count bigint;
        BEGIN
            IF TG_TABLE_NAME = 'accounts' THEN
                target_account_id := NEW.id;
            ELSE
                target_account_id := NEW.account_id;
            END IF;
            SELECT count(*) INTO opening_count
            FROM {qschema}.account_ledger_entries
            WHERE account_id = target_account_id
              AND entry_type = 'opening_balance';
            IF opening_count <> 1 THEN
                RAISE EXCEPTION 'Every account must have exactly one opening entry'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $function$
        """
    )
    op.execute("RESET ROLE")

    functions = (
        "guard_account_balance_write()",
        "apply_account_ledger_balance_secure()",
        "guard_account_ledger_insert_secure()",
        "assign_active_transaction_posting()",
        "lock_active_transaction_posting(integer)",
        "assert_financial_integrity()",
        "assert_active_slot_assigned()",
        "assert_account_opening_entry()",
    )
    op.execute(f"SET ROLE {qowner}")
    for function in functions:
        op.execute(f"REVOKE ALL ON FUNCTION {qschema}.{function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {qschema}.{function} TO {qmigrator}")
    op.execute(
        f"GRANT EXECUTE ON FUNCTION "
        f"{qschema}.lock_active_transaction_posting(integer) TO {qapp}"
    )
    op.execute("RESET ROLE")

    # Replace trigger bindings only; preceding migration functions remain intact
    # so downgrade can restore the exact prior trigger behavior.
    op.execute(f"DROP TRIGGER account_balance_ledger_guard ON {qschema}.accounts")
    op.execute(
        f"CREATE TRIGGER account_balance_ledger_guard BEFORE UPDATE OF balance "
        f"ON {qschema}.accounts FOR EACH ROW EXECUTE FUNCTION "
        f"{qschema}.guard_account_balance_write()"
    )
    op.execute(
        f"DROP TRIGGER account_ledger_entry_insert_guard "
        f"ON {qschema}.account_ledger_entries"
    )
    op.execute(
        f"CREATE TRIGGER account_ledger_entry_insert_guard BEFORE INSERT "
        f"ON {qschema}.account_ledger_entries FOR EACH ROW EXECUTE FUNCTION "
        f"{qschema}.guard_account_ledger_insert_secure()"
    )
    op.execute(
        f"DROP TRIGGER account_ledger_entry_apply_balance "
        f"ON {qschema}.account_ledger_entries"
    )
    op.execute(
        f"CREATE TRIGGER account_ledger_entry_apply_balance AFTER INSERT "
        f"ON {qschema}.account_ledger_entries FOR EACH ROW EXECUTE FUNCTION "
        f"{qschema}.apply_account_ledger_balance_secure()"
    )
    op.execute(
        f"CREATE TRIGGER account_ledger_entry_assign_active_posting AFTER INSERT "
        f"ON {qschema}.account_ledger_entries FOR EACH ROW EXECUTE FUNCTION "
        f"{qschema}.assign_active_transaction_posting()"
    )

    for trigger, table in (
        ("transaction_ledger_consistency", "transactions"),
        ("ledger_transaction_consistency", "account_ledger_entries"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {qschema}.{_q(table)}")
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER transaction_ledger_consistency
        AFTER INSERT OR UPDATE ON {qschema}.transactions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_financial_integrity()
        """
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER ledger_transaction_consistency
        AFTER INSERT ON {qschema}.account_ledger_entries
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_financial_integrity()
        """
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER active_slot_integrity
        AFTER INSERT OR UPDATE OR DELETE ON {qschema}.active_transaction_postings
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_financial_integrity()
        """
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER active_slot_assigned
        AFTER INSERT OR UPDATE ON {qschema}.active_transaction_postings
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_active_slot_assigned()
        """
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER account_requires_opening_entry
        AFTER INSERT ON {qschema}.accounts
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_account_opening_entry()
        """
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER ledger_requires_opening_entry
        AFTER INSERT ON {qschema}.account_ledger_entries
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_account_opening_entry()
        """
    )
    # SET CONSTRAINTS ALL IMMEDIATE above was needed to clear pending trigger
    # events before re-enabling the insert guard. Restore normal runtime
    # deferral for callers that run multiple revisions in one transaction.
    op.execute("SET CONSTRAINTS ALL DEFERRED")


def downgrade() -> None:
    schema = _schema_name()
    qschema = _q(schema)
    qowner = _q(LEDGER_OWNER)
    qmigrator = _q(MIGRATOR)
    qapp = _q(APP_ROLE)

    # Do not hide a broken projection during downgrade. Ledger and account data
    # are never dropped; only the reconstructible active-slot cache is removed.
    invalid_slot = (
        op.get_bind()
        .execute(
            sa.text(
                f"""
            SELECT transaction_id
            FROM {qschema}.active_transaction_postings
            WHERE ledger_entry_id IS NULL
            LIMIT 1
            """
            )
        )
        .scalar_one_or_none()
    )
    if invalid_slot is not None:
        raise RuntimeError(
            f"Cannot downgrade with an unassigned active slot: {invalid_slot}"
        )

    for trigger, table in (
        ("account_requires_opening_entry", "accounts"),
        ("ledger_requires_opening_entry", "account_ledger_entries"),
        ("active_slot_assigned", "active_transaction_postings"),
        ("active_slot_integrity", "active_transaction_postings"),
        ("ledger_transaction_consistency", "account_ledger_entries"),
        ("transaction_ledger_consistency", "transactions"),
        ("account_ledger_entry_assign_active_posting", "account_ledger_entries"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {qschema}.{_q(table)}")

    op.execute(
        f"DROP TRIGGER account_ledger_entry_insert_guard "
        f"ON {qschema}.account_ledger_entries"
    )
    op.execute(
        f"CREATE TRIGGER account_ledger_entry_insert_guard BEFORE INSERT "
        f"ON {qschema}.account_ledger_entries FOR EACH ROW "
        f"EXECUTE FUNCTION {qschema}.guard_account_ledger_insert()"
    )
    op.execute(
        f"DROP TRIGGER account_ledger_entry_apply_balance "
        f"ON {qschema}.account_ledger_entries"
    )
    op.execute(
        f"CREATE TRIGGER account_ledger_entry_apply_balance AFTER INSERT "
        f"ON {qschema}.account_ledger_entries FOR EACH ROW "
        f"EXECUTE FUNCTION {qschema}.apply_account_ledger_balance()"
    )
    # The previous trigger is SECURITY INVOKER and updates accounts.balance
    # as the inserting runtime role. Restore only the column privilege needed
    # by that old trigger; the guard trigger still rejects direct balance edits.
    op.execute(f"GRANT UPDATE (balance) ON {qschema}.accounts TO {qapp}")
    op.execute(f"DROP TRIGGER account_balance_ledger_guard ON {qschema}.accounts")
    op.execute(
        f"CREATE TRIGGER account_balance_ledger_guard BEFORE UPDATE OF balance "
        f"ON {qschema}.accounts FOR EACH ROW "
        f"EXECUTE FUNCTION {qschema}.guard_account_balance_update()"
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER transaction_ledger_consistency
        AFTER INSERT OR UPDATE ON {qschema}.transactions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_transaction_ledger_consistency()
        """
    )
    op.execute(
        f"""
        CREATE CONSTRAINT TRIGGER ledger_transaction_consistency
        AFTER INSERT ON {qschema}.account_ledger_entries
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {qschema}.assert_transaction_ledger_consistency()
        """
    )

    op.execute(f"DROP TABLE {qschema}.active_transaction_postings")
    op.drop_constraint(
        "uq_account_ledger_entries_id_account_transaction",
        "account_ledger_entries",
        schema=schema,
        type_="unique",
    )
    transaction_account_fk = _transaction_account_fk_name(schema)
    op.drop_constraint(
        transaction_account_fk,
        "transactions",
        schema=schema,
        type_="foreignkey",
    )
    op.create_foreign_key(
        transaction_account_fk,
        "transactions",
        "accounts",
        ["account_id"],
        ["id"],
        source_schema=schema,
        referent_schema=schema,
        deferrable=False,
    )

    op.execute(
        f"REVOKE SELECT (id, archived_at, balance), UPDATE (balance) "
        f"ON {qschema}.accounts FROM {qowner}"
    )
    op.execute(
        f"REVOKE SELECT (id, account_id, amount, transaction_type, voided_at), "
        f"UPDATE (description) ON {qschema}.transactions FROM {qowner}"
    )
    op.execute(f"REVOKE SELECT ON {qschema}.account_ledger_entries FROM {qowner}")

    functions = (
        "assert_account_opening_entry()",
        "assert_active_slot_assigned()",
        "assert_financial_integrity()",
        "lock_active_transaction_posting(integer)",
        "assign_active_transaction_posting()",
        "guard_account_ledger_insert_secure()",
        "apply_account_ledger_balance_secure()",
        "guard_account_balance_write()",
    )
    op.execute(f"SET ROLE {qowner}")
    for function in functions:
        if function == "lock_active_transaction_posting(integer)":
            op.execute(f"REVOKE EXECUTE ON FUNCTION {qschema}.{function} FROM {qapp}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION {qschema}.{function} FROM {qmigrator}")
        op.execute(f"DROP FUNCTION {qschema}.{function}")
    op.execute("RESET ROLE")
