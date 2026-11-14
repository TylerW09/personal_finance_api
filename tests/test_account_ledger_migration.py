import importlib.util
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from personal_finance_api.database import engine, get_db
from personal_finance_api.main import app
from personal_finance_api.models import Account, AccountLedgerEntry
from personal_finance_api.security import create_access_token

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


@pytest.fixture
def ledger_api(migrated_legacy_schema):
    db = Session(
        bind=migrated_legacy_schema,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Authorization": f"Bearer {create_access_token({'sub': '1'})}"}

    try:
        yield client, db, headers
    finally:
        app.dependency_overrides.pop(get_db, None)
        db.close()


def test_account_creation_posts_exactly_one_opening_entry_including_zero(ledger_api):
    client, db, headers = ledger_api

    for balance in ("0.00", "125.50"):
        response = client.post(
            "/accounts/",
            json={
                "account_name": f"New {balance}",
                "account_type": "checking",
                "balance": balance,
                "currency": "USD",
            },
            headers=headers,
        )

        assert response.status_code == 201
        account_id = response.json()["id"]
        assert response.json()["balance"] == balance
        entries = (
            db.query(AccountLedgerEntry)
            .filter_by(account_id=account_id, entry_type="opening_balance")
            .all()
        )
        assert len(entries) == 1
        assert entries[0].signed_amount == Decimal(balance)
        assert entries[0].created_by_user_id == 1


def test_account_creation_commit_failure_rolls_back_account_and_opening_entry(ledger_api):
    client, db, headers = ledger_api

    def fail_commit(_session):
        raise RuntimeError("simulated commit failure")

    event.listen(db, "before_commit", fail_commit)
    try:
        response = client.post(
            "/accounts/",
            json={
                "account_name": "Creation rollback",
                "account_type": "checking",
                "balance": "42.00",
                "currency": "USD",
            },
            headers=headers,
        )
    finally:
        event.remove(db, "before_commit", fail_commit)

    assert response.status_code == 500
    assert db.query(Account).filter_by(account_name="Creation rollback").count() == 0
    assert (
        db.query(AccountLedgerEntry)
        .filter_by(entry_type="opening_balance", description="Opening balance")
        .join(Account)
        .filter(Account.account_name == "Creation rollback")
        .count()
        == 0
    )


def test_balance_patch_posts_signed_adjustment_and_metadata_only_posts_none(ledger_api):
    client, db, headers = ledger_api
    starting_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    metadata_response = client.patch(
        "/accounts/10",
        json={"account_name": "Renamed checking"},
        headers=headers,
    )
    assert metadata_response.status_code == 200
    assert metadata_response.json()["account_name"] == "Renamed checking"
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == starting_count

    response = client.patch(
        "/accounts/10",
        json={"balance": "1000.00", "currency": "CAD"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["balance"] == "1000.00"
    assert response.json()["currency"] == "CAD"

    entries = (
        db.query(AccountLedgerEntry)
        .filter_by(account_id=10, entry_type="balance_adjustment")
        .all()
    )
    assert len(entries) == 1
    assert entries[0].signed_amount == Decimal("-250.00")
    assert entries[0].created_by_user_id == 1


def test_balance_increase_and_noop_patch_post_only_the_increase(ledger_api):
    client, db, headers = ledger_api
    starting_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    increase = client.patch(
        "/accounts/10",
        json={"balance": "1500.00"},
        headers=headers,
    )
    assert increase.status_code == 200
    assert increase.json()["balance"] == "1500.00"

    noop = client.patch(
        "/accounts/10",
        json={"balance": "1500.00"},
        headers=headers,
    )
    assert noop.status_code == 200
    assert noop.json()["balance"] == "1500.00"

    adjustments = (
        db.query(AccountLedgerEntry)
        .filter_by(account_id=10, entry_type="balance_adjustment")
        .all()
    )
    assert len(adjustments) == 1
    assert adjustments[0].signed_amount == Decimal("250.00")
    assert adjustments[0].created_by_user_id == 1
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == starting_count + 1


@pytest.mark.parametrize(
    ("payload", "expected_status"),
    [({}, 400), ({"balance": None}, 422)],
)
def test_invalid_account_patch_does_not_create_ledger_entries(
    ledger_api, payload, expected_status
):
    client, db, headers = ledger_api
    starting_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    response = client.patch("/accounts/10", json=payload, headers=headers)

    assert response.status_code == expected_status
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == starting_count


def test_balance_patch_commit_failure_rolls_back_metadata_and_ledger(ledger_api):
    client, db, _ = ledger_api
    original_name = db.query(Account).filter_by(id=10).one().account_name
    original_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    def fail_commit(_session):
        raise RuntimeError("simulated commit failure")

    event.listen(db, "before_commit", fail_commit)
    try:
        response = client.patch(
            "/accounts/10",
            json={"account_name": "Should roll back", "balance": "999.00"},
            headers={"Authorization": f"Bearer {create_access_token({'sub': '1'})}"},
        )
    finally:
        event.remove(db, "before_commit", fail_commit)

    assert response.status_code == 500
    db.expire_all()
    account = db.query(Account).filter_by(id=10).one()
    assert account.account_name == original_name
    assert account.balance == Decimal("1250.00")
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == original_count


def _create_legacy_schema(connection):
    connection.exec_driver_sql(
        """
        CREATE TABLE users (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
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
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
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
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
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
    (
        expense_original_id,
        expense_account_id,
        expense_transaction_id,
        expense_signed_amount,
    ) = connection.execute(
        text(
            "SELECT id, account_id, transaction_id, signed_amount "
            "FROM account_ledger_entries WHERE entry_type = 'transaction' "
            "AND transaction_id = 21"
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
            "account_id": expense_account_id,
            "signed_amount": -expense_signed_amount + 1,
            "transaction_id": expense_transaction_id,
            "original_id": expense_original_id,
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
