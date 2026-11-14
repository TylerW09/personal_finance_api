import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from personal_finance_api.database import engine

MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "5b62a9e1c403_add_account_ledger.py"
)
MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "account_ledger_migration", MIGRATION_PATH
)
assert MIGRATION_SPEC and MIGRATION_SPEC.loader
ledger_migration = importlib.util.module_from_spec(MIGRATION_SPEC)
MIGRATION_SPEC.loader.exec_module(ledger_migration)


@pytest.fixture
def migrated_legacy_schema():
    if engine.dialect.name != "postgresql":
        pytest.skip("Ledger migration integration tests require PostgreSQL")

    connection = engine.connect()
    transaction = connection.begin()
    schema_name = f"ledger_migration_{uuid4().hex}"

    try:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema_name}"')
        connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema_name}"')
        _create_legacy_schema(connection)
        _insert_legacy_data(connection)

        context = MigrationContext.configure(connection)
        with Operations.context(context):
            ledger_migration.upgrade()

        yield connection
    finally:
        transaction.rollback()
        connection.close()


def _create_legacy_schema(connection):
    connection.exec_driver_sql(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            email VARCHAR UNIQUE NOT NULL,
            hashed_password VARCHAR NOT NULL,
            first_name VARCHAR NOT NULL,
            last_name VARCHAR NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            account_name VARCHAR NOT NULL,
            account_type VARCHAR NOT NULL,
            balance NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
            currency VARCHAR(3) NOT NULL DEFAULT 'USD',
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE transactions (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
            transaction_type VARCHAR NOT NULL
                CHECK (transaction_type IN ('income', 'expense')),
            description VARCHAR NOT NULL,
            category VARCHAR NOT NULL,
            transaction_date DATE NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        """
    )
    connection.exec_driver_sql(
        "CREATE INDEX ix_transactions_account_id ON transactions(account_id)"
    )


def _insert_legacy_data(connection):
    connection.execute(
        text(
            "INSERT INTO users (id, email, hashed_password, first_name, last_name) "
            "VALUES (1, 'ledger-test@example.com', 'hash', 'Ledger', 'Test')"
        )
    )
    connection.execute(
        text(
            "INSERT INTO accounts "
            "(id, user_id, account_name, account_type, balance, currency) "
            "VALUES (10, 1, 'Checking', 'checking', 1250.00, 'USD'), "
            "(11, 1, 'Savings', 'savings', 0.00, 'USD'), "
            "(12, 1, 'Overdrawn', 'checking', -40.00, 'USD')"
        )
    )
    connection.execute(
        text(
            "INSERT INTO transactions "
            "(id, account_id, amount, transaction_type, description, category, "
            "transaction_date) VALUES "
            "(20, 10, 500.00, 'income', 'Salary', 'income', '2026-01-01'), "
            "(21, 10, 250.00, 'expense', 'Rent', 'housing', '2026-01-02'), "
            "(22, 12, 35.00, 'expense', 'Fee', 'banking', '2026-01-03')"
        )
    )


def test_migration_preserves_existing_balances_and_reconciles(migrated_legacy_schema):
    connection = migrated_legacy_schema

    account_balances = dict(
        connection.execute(text("SELECT id, balance FROM accounts")).all()
    )
    ledger_totals = dict(
        connection.execute(
            text(
                "SELECT accounts.id, COALESCE(SUM(account_ledger_entries.signed_amount), 0) "
                "FROM accounts LEFT JOIN account_ledger_entries "
                "ON account_ledger_entries.account_id = accounts.id "
                "GROUP BY accounts.id"
            )
        ).all()
    )

    assert account_balances == {10: 1250, 11: 0, 12: -40}
    assert ledger_totals == account_balances

    entry_types = dict(
        connection.execute(
            text(
                "SELECT account_id, entry_type FROM account_ledger_entries "
                "WHERE entry_type = 'migration_adjustment'"
            )
        ).all()
    )
    assert entry_types == {10: "migration_adjustment", 12: "migration_adjustment"}


def test_database_enforces_reversal_rules_and_ledger_immutability(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    original_id, account_id, transaction_id, signed_amount = connection.execute(
        text(
            "SELECT id, account_id, transaction_id, signed_amount "
            "FROM account_ledger_entries WHERE entry_type = 'transaction' "
            "AND transaction_id = 20"
        )
    ).one()

    valid_reversal_id = connection.execute(
        text(
            "INSERT INTO account_ledger_entries "
            "(account_id, entry_type, signed_amount, transaction_id, "
            "reverses_entry_id) VALUES "
            "(:account_id, 'reversal', :signed_amount, :transaction_id, :original_id) "
            "RETURNING id"
        ),
        {
            "account_id": account_id,
            "signed_amount": -signed_amount,
            "transaction_id": transaction_id,
            "original_id": original_id,
        },
    ).scalar_one()

    account_balance = connection.execute(
        text("SELECT balance FROM accounts WHERE id = :account_id"),
        {"account_id": account_id},
    ).scalar_one()
    ledger_total = connection.execute(
        text(
            "SELECT SUM(signed_amount) FROM account_ledger_entries "
            "WHERE account_id = :account_id"
        ),
        {"account_id": account_id},
    ).scalar_one()
    assert account_balance == ledger_total

    _assert_rejected(
        connection,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, transaction_id, reverses_entry_id) "
        "VALUES (:account_id, 'reversal', :signed_amount, :transaction_id, :original_id)",
        {
            "account_id": account_id,
            "signed_amount": -signed_amount,
            "transaction_id": transaction_id,
            "original_id": original_id,
        },
    )

    _assert_rejected(
        connection,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, transaction_id, reverses_entry_id) "
        "VALUES (:account_id, 'reversal', :signed_amount, :transaction_id, :target_id)",
        {
            "account_id": account_id,
            "signed_amount": signed_amount,
            "transaction_id": transaction_id,
            "target_id": valid_reversal_id,
        },
    )

    _assert_rejected(
        connection,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, transaction_id, reverses_entry_id) "
        "VALUES (:account_id, 'reversal', :signed_amount, :transaction_id, :original_id)",
        {
            "account_id": account_id,
            "signed_amount": -signed_amount + 1,
            "transaction_id": transaction_id,
            "original_id": connection.execute(
                text(
                    "SELECT id FROM account_ledger_entries "
                    "WHERE entry_type = 'transaction' AND transaction_id = 21"
                )
            ).scalar_one(),
        },
    )

    other_account_id = connection.execute(
        text("SELECT id FROM accounts WHERE id <> :account_id LIMIT 1"),
        {"account_id": account_id},
    ).scalar_one()
    _assert_rejected(
        connection,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, transaction_id, reverses_entry_id) "
        "VALUES (:account_id, 'reversal', :signed_amount, :transaction_id, :original_id)",
        {
            "account_id": other_account_id,
            "signed_amount": -signed_amount,
            "transaction_id": transaction_id,
            "original_id": original_id,
        },
    )

    _assert_rejected(
        connection,
        "UPDATE account_ledger_entries SET signed_amount = 1 WHERE id = :entry_id",
        {"entry_id": original_id},
    )
    _assert_rejected(
        connection,
        "DELETE FROM account_ledger_entries WHERE id = :entry_id",
        {"entry_id": original_id},
    )
    _assert_rejected(
        connection,
        "TRUNCATE account_ledger_entries",
        {},
    )


def test_downgrade_refuses_to_destroy_populated_ledger(migrated_legacy_schema):
    connection = migrated_legacy_schema
    context = MigrationContext.configure(connection)
    savepoint = connection.begin_nested()

    try:
        with (
            Operations.context(context),
            pytest.raises(DBAPIError, match="Cannot downgrade"),
        ):
            ledger_migration.downgrade()
    finally:
        savepoint.rollback()

    assert connection.execute(
        text("SELECT COUNT(*) FROM account_ledger_entries")
    ).scalar_one() > 0


def _assert_rejected(connection, statement, parameters):
    savepoint = connection.begin_nested()
    try:
        with pytest.raises(DBAPIError):
            connection.execute(text(statement), parameters)
    finally:
        savepoint.rollback()
