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
from personal_finance_api.models import Account, AccountLedgerEntry, Transaction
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
TRANSACTION_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "3ad4bc72e8f1_add_transaction_voided_at.py"
)
TRANSACTION_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "transaction_voided_at_migration", TRANSACTION_MIGRATION_PATH
)
assert TRANSACTION_MIGRATION_SPEC and TRANSACTION_MIGRATION_SPEC.loader
transaction_migration = importlib.util.module_from_spec(TRANSACTION_MIGRATION_SPEC)
TRANSACTION_MIGRATION_SPEC.loader.exec_module(transaction_migration)
ARCHIVE_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "84d8c61fa3b2_archive_accounts.py"
)
ARCHIVE_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "account_archive_migration", ARCHIVE_MIGRATION_PATH
)
assert ARCHIVE_MIGRATION_SPEC and ARCHIVE_MIGRATION_SPEC.loader
archive_migration = importlib.util.module_from_spec(ARCHIVE_MIGRATION_SPEC)
ARCHIVE_MIGRATION_SPEC.loader.exec_module(archive_migration)
INTEGRITY_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "b7c7d92e1a04_enforce_ledger_integrity.py"
)
INTEGRITY_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "account_ledger_integrity_migration", INTEGRITY_MIGRATION_PATH
)
assert INTEGRITY_MIGRATION_SPEC and INTEGRITY_MIGRATION_SPEC.loader
integrity_migration = importlib.util.module_from_spec(INTEGRITY_MIGRATION_SPEC)
INTEGRITY_MIGRATION_SPEC.loader.exec_module(integrity_migration)
INITIAL_BALANCE_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "c84f31a7d209_require_zero_account_insert_balance.py"
)
INITIAL_BALANCE_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "account_initial_balance_migration", INITIAL_BALANCE_MIGRATION_PATH
)
assert INITIAL_BALANCE_MIGRATION_SPEC and INITIAL_BALANCE_MIGRATION_SPEC.loader
initial_balance_migration = importlib.util.module_from_spec(
    INITIAL_BALANCE_MIGRATION_SPEC
)
INITIAL_BALANCE_MIGRATION_SPEC.loader.exec_module(initial_balance_migration)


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
            transaction_migration.upgrade()
            archive_migration.upgrade()
            integrity_migration.upgrade()
            initial_balance_migration.upgrade()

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


def test_account_delete_archives_without_removing_financial_history(ledger_api):
    client, db, headers = ledger_api
    original_balance = db.query(Account).filter_by(id=10).one().balance
    original_entry_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()
    original_transaction_count = db.query(Transaction).filter_by(account_id=10).count()

    response = client.delete("/accounts/10", headers=headers)

    assert response.status_code == 204
    db.expire_all()
    account = db.query(Account).filter_by(id=10).one()
    assert account.archived_at is not None
    assert account.balance == original_balance
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == original_entry_count
    assert db.query(Transaction).filter_by(account_id=10).count() == original_transaction_count

    listed_accounts = client.get("/accounts/", headers=headers).json()
    assert 10 not in {item["id"] for item in listed_accounts}
    assert client.get("/accounts/10", headers=headers).status_code == 404

    # Archived transaction history remains readable, but cannot be financially
    # changed after the account has been archived.
    assert client.get("/transactions/20", headers=headers).status_code == 200
    assert client.patch(
        "/transactions/20", json={"amount": "510.00"}, headers=headers
    ).status_code == 409
    assert client.delete("/transactions/20", headers=headers).status_code == 409
    assert client.post(
        "/transactions/",
        json={
            "account_id": 10,
            "amount": "5.00",
            "transaction_type": "income",
            "description": "Rejected for archived account",
            "category": "income",
            "transaction_date": "2026-02-07",
        },
        headers=headers,
    ).status_code == 404
    assert client.delete("/accounts/10", headers=headers).status_code == 404


def test_reconciliation_finds_discrepancies_including_archived_accounts(ledger_api):
    client, db, headers = ledger_api
    assert client.get("/accounts/reconciliation", headers=headers).json() == []

    archive_response = client.delete("/accounts/12", headers=headers)
    assert archive_response.status_code == 204
    db.execute(
        text("ALTER TABLE accounts DISABLE TRIGGER account_balance_ledger_guard")
    )
    try:
        db.execute(text("UPDATE accounts SET balance = balance + 1 WHERE id = 12"))
    finally:
        db.execute(
            text("ALTER TABLE accounts ENABLE TRIGGER account_balance_ledger_guard")
        )

    response = client.get("/accounts/reconciliation", headers=headers)

    assert response.status_code == 200
    assert response.json() == [
        {
            "account_id": 12,
            "account_name": "Overdrawn",
            "cached_balance": "-39.00",
            "ledger_balance": "-40.00",
            "difference": "-1.00",
        }
    ]


def test_reconciliation_is_owner_scoped_and_does_not_mutate_state(ledger_api):
    client, db, headers = ledger_api
    db.execute(
        text(
            "INSERT INTO users (id, email, hashed_password, first_name, last_name) "
            "VALUES (2, 'other-ledger-user@example.test', 'hash', 'Other', 'User')"
        )
    )
    other_user_id = db.execute(
        text("SELECT id FROM users WHERE email = 'other-ledger-user@example.test'")
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO accounts (id, user_id, account_name, account_type, balance) "
            "VALUES (13, :user_id, 'Other account', 'checking', 0)"
        ),
        {"user_id": other_user_id},
    )
    other_account_id = db.execute(
        text("SELECT id FROM accounts WHERE user_id = :user_id"),
        {"user_id": other_user_id},
    ).scalar_one()

    db.execute(
        text("ALTER TABLE accounts DISABLE TRIGGER account_balance_ledger_guard")
    )
    try:
        db.execute(
            text("UPDATE accounts SET balance = 1 WHERE id = :account_id"),
            {"account_id": other_account_id},
        )
    finally:
        db.execute(
            text("ALTER TABLE accounts ENABLE TRIGGER account_balance_ledger_guard")
        )

    before_accounts = db.execute(
        text("SELECT id, balance FROM accounts ORDER BY id")
    ).all()
    before_entries = db.execute(
        text("SELECT id, account_id, signed_amount FROM account_ledger_entries ORDER BY id")
    ).all()

    response = client.get("/accounts/reconciliation", headers=headers)

    assert response.status_code == 200
    assert response.json() == []
    assert db.execute(
        text("SELECT id, balance FROM accounts ORDER BY id")
    ).all() == before_accounts
    assert db.execute(
        text("SELECT id, account_id, signed_amount FROM account_ledger_entries ORDER BY id")
    ).all() == before_entries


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


def test_transaction_creation_posts_to_ledger_and_updates_cached_balance(ledger_api):
    client, db, headers = ledger_api
    response = client.post(
        "/transactions/",
        json={
            "account_id": 10,
            "amount": "75.00",
            "transaction_type": "income",
            "description": "Interest",
            "category": "income",
            "transaction_date": "2026-02-01",
        },
        headers=headers,
    )

    assert response.status_code == 201
    transaction_id = response.json()["id"]
    account = db.query(Account).filter_by(id=10).one()
    assert account.balance == Decimal("1325.00")
    posting = (
        db.query(AccountLedgerEntry)
        .filter_by(transaction_id=transaction_id, entry_type="transaction")
        .one()
    )
    assert posting.signed_amount == Decimal("75.00")
    assert posting.created_by_user_id == 1


def test_transaction_creation_commit_failure_rolls_back_transaction_ledger_and_balance(
    ledger_api,
):
    client, db, headers = ledger_api
    before_balance = db.query(Account).filter_by(id=10).one().balance
    before_transactions = db.query(Transaction).count()
    before_entries = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    def fail_commit(_session):
        raise RuntimeError("simulated commit failure")

    event.listen(db, "before_commit", fail_commit)
    try:
        response = client.post(
            "/transactions/",
            json={
                "account_id": 10,
                "amount": "90.00",
                "transaction_type": "income",
                "description": "Should roll back",
                "category": "income",
                "transaction_date": "2026-02-05",
            },
            headers=headers,
        )
    finally:
        event.remove(db, "before_commit", fail_commit)

    assert response.status_code == 500
    db.expire_all()
    assert db.query(Transaction).count() == before_transactions
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == before_entries
    assert db.query(Account).filter_by(id=10).one().balance == before_balance


def test_transaction_update_reverses_prior_effect_and_nonfinancial_edit_is_ledger_neutral(
    ledger_api,
):
    client, db, headers = ledger_api
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": 10,
            "amount": "100.00",
            "transaction_type": "expense",
            "description": "Initial purchase",
            "category": "shopping",
            "transaction_date": "2026-02-02",
        },
        headers=headers,
    )
    transaction_id = create_response.json()["id"]
    before_update_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    update_response = client.patch(
        f"/transactions/{transaction_id}",
        json={"amount": "60.00"},
        headers=headers,
    )
    assert update_response.status_code == 200
    assert update_response.json()["amount"] == "60.00"
    assert db.query(Account).filter_by(id=10).one().balance == Decimal("1190.00")

    transaction_entries = (
        db.query(AccountLedgerEntry)
        .filter_by(transaction_id=transaction_id)
        .order_by(AccountLedgerEntry.id)
        .all()
    )
    assert [entry.entry_type for entry in transaction_entries] == [
        "transaction",
        "reversal",
        "transaction",
    ]
    assert [entry.signed_amount for entry in transaction_entries] == [
        Decimal("-100.00"),
        Decimal("100.00"),
        Decimal("-60.00"),
    ]
    assert transaction_entries[1].reverses_entry_id == transaction_entries[0].id
    assert transaction_entries[1].created_by_user_id == 1
    assert transaction_entries[2].created_by_user_id == 1

    nonfinancial_response = client.patch(
        f"/transactions/{transaction_id}",
        json={"description": "Corrected description", "amount": "60.00"},
        headers=headers,
    )
    assert nonfinancial_response.status_code == 200
    assert nonfinancial_response.json()["description"] == "Corrected description"
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count()
        == before_update_count + 2
    )


def test_transaction_type_change_reverses_expense_and_posts_income(ledger_api):
    client, db, headers = ledger_api
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": 10,
            "amount": "100.00",
            "transaction_type": "expense",
            "description": "Type correction",
            "category": "general",
            "transaction_date": "2026-02-06",
        },
        headers=headers,
    )
    transaction_id = create_response.json()["id"]
    assert db.query(Account).filter_by(id=10).one().balance == Decimal("1150.00")

    update_response = client.patch(
        f"/transactions/{transaction_id}",
        json={"amount": "60.00", "transaction_type": "income"},
        headers=headers,
    )

    assert update_response.status_code == 200
    assert update_response.json()["transaction_type"] == "income"
    assert update_response.json()["amount"] == "60.00"
    assert db.query(Account).filter_by(id=10).one().balance == Decimal("1310.00")

    entries = (
        db.query(AccountLedgerEntry)
        .filter_by(transaction_id=transaction_id)
        .order_by(AccountLedgerEntry.id)
        .all()
    )
    assert [entry.entry_type for entry in entries] == [
        "transaction",
        "reversal",
        "transaction",
    ]
    assert [entry.signed_amount for entry in entries] == [
        Decimal("-100.00"),
        Decimal("100.00"),
        Decimal("60.00"),
    ]
    assert entries[1].reverses_entry_id == entries[0].id


def test_transaction_delete_voids_preserves_history_and_prevents_duplicate_effects(
    ledger_api,
):
    client, db, headers = ledger_api
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": 10,
            "amount": "40.00",
            "transaction_type": "expense",
            "description": "Voided purchase",
            "category": "shopping",
            "transaction_date": "2026-02-03",
        },
        headers=headers,
    )
    transaction_id = create_response.json()["id"]
    balance_after_create = db.query(Account).filter_by(id=10).one().balance

    delete_response = client.delete(f"/transactions/{transaction_id}", headers=headers)
    assert delete_response.status_code == 204
    assert db.query(Account).filter_by(id=10).one().balance == balance_after_create + 40

    stored_transaction = db.query(Transaction).filter_by(id=transaction_id).one()
    assert stored_transaction.voided_at is not None
    entries_after_void = (
        db.query(AccountLedgerEntry).filter_by(transaction_id=transaction_id).count()
    )
    assert entries_after_void == 2
    assert client.get(f"/transactions/{transaction_id}", headers=headers).status_code == 404
    listed_ids = {
        item["id"] for item in client.get("/transactions/", headers=headers).json()
    }
    assert transaction_id not in listed_ids

    repeat_delete = client.delete(f"/transactions/{transaction_id}", headers=headers)
    assert repeat_delete.status_code == 404
    assert db.query(Account).filter_by(id=10).one().balance == balance_after_create + 40
    assert (
        db.query(AccountLedgerEntry).filter_by(transaction_id=transaction_id).count()
        == entries_after_void
    )


def test_transaction_update_commit_failure_rolls_back_transaction_and_ledger(ledger_api):
    client, db, headers = ledger_api
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": 10,
            "amount": "25.00",
            "transaction_type": "expense",
            "description": "Original",
            "category": "shopping",
            "transaction_date": "2026-02-04",
        },
        headers=headers,
    )
    transaction_id = create_response.json()["id"]
    before_balance = db.query(Account).filter_by(id=10).one().balance
    before_count = db.query(AccountLedgerEntry).filter_by(account_id=10).count()

    def fail_commit(_session):
        raise RuntimeError("simulated commit failure")

    event.listen(db, "before_commit", fail_commit)
    try:
        response = client.patch(
            f"/transactions/{transaction_id}",
            json={"amount": "35.00", "description": "Should roll back"},
            headers=headers,
        )
    finally:
        event.remove(db, "before_commit", fail_commit)

    assert response.status_code == 500
    db.expire_all()
    stored_transaction = db.query(Transaction).filter_by(id=transaction_id).one()
    assert stored_transaction.amount == Decimal("25.00")
    assert stored_transaction.description == "Original"
    assert db.query(Account).filter_by(id=10).one().balance == before_balance
    assert db.query(AccountLedgerEntry).filter_by(account_id=10).count() == before_count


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
    assert connection.execute(
        text("SELECT COUNT(*) FROM transactions WHERE voided_at IS NOT NULL")
    ).scalar_one() == 0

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
    connection.execute(
        text(
            "INSERT INTO account_ledger_entries "
            "(account_id, entry_type, signed_amount, transaction_id) "
            "VALUES (:account_id, 'transaction', :signed_amount, :transaction_id)"
        ),
        {
            "account_id": account_id,
            "signed_amount": signed_amount,
            "transaction_id": transaction_id,
        },
    )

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


def test_database_guards_cached_balance_and_archived_account_postings(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    _assert_rejected(
        connection,
        "UPDATE accounts SET balance = balance + 1 WHERE id = 10",
        {},
    )
    _assert_rejected(
        connection,
        "INSERT INTO accounts "
        "(id, user_id, account_name, account_type, balance, currency) "
        "VALUES (14, 1, 'Unledgered account', 'checking', 5, 'USD')",
        {},
    )

    connection.execute(text("UPDATE accounts SET archived_at = now() WHERE id = 10"))
    _assert_rejected(
        connection,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, description) "
        "VALUES (10, 'balance_adjustment', 1, 'Must be rejected')",
        {},
    )


def test_database_guards_duplicate_active_transaction_postings(
    migrated_legacy_schema,
):
    _assert_rejected(
        migrated_legacy_schema,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, transaction_id) "
        "VALUES (10, 'transaction', 500, 20)",
        {},
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE transactions SET amount = 501 WHERE id = 20",
        "UPDATE transactions SET voided_at = now() WHERE id = 20",
        (
            "INSERT INTO transactions "
            "(account_id, amount, transaction_type, description, category, transaction_date) "
            "VALUES (10, 10, 'income', 'No posting', 'test', '2026-01-04')"
        ),
    ],
)
def test_database_requires_matching_active_posting_at_commit(
    migrated_legacy_schema, statement
):
    connection = migrated_legacy_schema
    savepoint = connection.begin_nested()
    try:
        connection.execute(text(statement))
        with pytest.raises(DBAPIError, match="Active transaction|Voided transactions"):
            connection.execute(
                text(
                    "SET CONSTRAINTS transaction_ledger_consistency, "
                    "ledger_transaction_consistency IMMEDIATE"
                )
            )
    finally:
        savepoint.rollback()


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


def test_transaction_downgrade_refuses_to_discard_void_history(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    context = MigrationContext.configure(connection)
    savepoint = connection.begin_nested()

    try:
        connection.execute(
            text("UPDATE transactions SET voided_at = now() WHERE id = 20")
        )
        with (
            Operations.context(context),
            pytest.raises(DBAPIError, match="voided transaction history exists"),
        ):
            transaction_migration.downgrade()
    finally:
        savepoint.rollback()

    assert connection.execute(
        text("SELECT voided_at FROM transactions WHERE id = 20")
    ).scalar_one() is None


def test_account_archive_downgrade_refuses_to_discard_archive_state(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    context = MigrationContext.configure(connection)
    savepoint = connection.begin_nested()

    try:
        connection.execute(text("UPDATE accounts SET archived_at = now() WHERE id = 10"))
        with (
            Operations.context(context),
            pytest.raises(DBAPIError, match="archived account history exists"),
        ):
            archive_migration.downgrade()
    finally:
        savepoint.rollback()

    assert connection.execute(
        text("SELECT archived_at FROM accounts WHERE id = 10")
    ).scalar_one() is None


def _assert_rejected(connection, statement, parameters):
    savepoint = connection.begin_nested()
    try:
        with pytest.raises(DBAPIError):
            connection.execute(text(statement), parameters)
    finally:
        savepoint.rollback()
