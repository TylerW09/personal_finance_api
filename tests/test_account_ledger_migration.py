import importlib.util
import os
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command
from personal_finance_api.database import (
    get_db,
    get_runtime_engine,
    validate_test_database_connection,
)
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
HARDENING_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "e95c4d1a7f30_harden_ledger_roles_and_active_postings.py"
)
HARDENING_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "ledger_hardening_migration", HARDENING_MIGRATION_PATH
)
assert HARDENING_MIGRATION_SPEC and HARDENING_MIGRATION_SPEC.loader
hardening_migration = importlib.util.module_from_spec(HARDENING_MIGRATION_SPEC)
HARDENING_MIGRATION_SPEC.loader.exec_module(hardening_migration)

PROJECT_ROOT = Path(__file__).parents[1]
PRE_HARDENING_REVISION = "c84f31a7d209"
HARDENING_REVISION = "e95c4d1a7f30"


def _run_schema_migration(schema_name, direction, revision, *, connection=None):
    saved_app_env = os.environ.get("APP_ENV")
    saved_migration_url = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    saved_pgoptions = os.environ.get("PGOPTIONS")
    os.environ["APP_ENV"] = "test"
    os.environ["PGOPTIONS"] = f"-csearch_path={schema_name},public"

    try:
        config = Config(str(PROJECT_ROOT / "alembic.ini"))
        if connection is not None:
            config.attributes["connection"] = connection
        if direction == "upgrade":
            command.upgrade(config, revision)
        elif direction == "downgrade":
            command.downgrade(config, revision)
        else:
            raise ValueError(f"Unsupported migration direction: {direction}")
    finally:
        if saved_app_env is None:
            os.environ.pop("APP_ENV", None)
        else:
            os.environ["APP_ENV"] = saved_app_env
        if saved_migration_url is None:
            os.environ.pop("TEST_MIGRATION_DATABASE_URL", None)
        else:
            os.environ["TEST_MIGRATION_DATABASE_URL"] = saved_migration_url
        if saved_pgoptions is None:
            os.environ.pop("PGOPTIONS", None)
        else:
            os.environ["PGOPTIONS"] = saved_pgoptions


def _financial_snapshot(connection):
    return {
        "users": tuple(
            connection.execute(
                text("SELECT id, email, hashed_password FROM users ORDER BY id")
            ).all()
        ),
        "accounts": tuple(
            connection.execute(
                text(
                    "SELECT id, user_id, account_name, account_type, balance, "
                    "currency, archived_at FROM accounts ORDER BY id"
                )
            ).all()
        ),
        "transactions": tuple(
            connection.execute(
                text(
                    "SELECT id, account_id, amount, transaction_type, description, "
                    "category, transaction_date, voided_at FROM transactions ORDER BY id"
                )
            ).all()
        ),
        "ledger": tuple(
            connection.execute(
                text(
                    "SELECT id, account_id, entry_type, signed_amount, "
                    "transaction_id, reverses_entry_id, created_by_user_id, "
                    "description, created_at FROM account_ledger_entries ORDER BY id"
                )
            ).all()
        ),
    }


def _schema_snapshot(connection):
    return tuple(
        connection.execute(
            text(
                """
                SELECT 'relation' AS kind, relation.relname AS object_name,
                       relation.relkind::text AS detail
                FROM pg_class AS relation
                JOIN pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = current_schema()
                  AND relation.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                UNION ALL
                SELECT 'trigger', trigger_row.tgname, relation.relname
                FROM pg_trigger AS trigger_row
                JOIN pg_class AS relation ON relation.oid = trigger_row.tgrelid
                JOIN pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = current_schema()
                  AND NOT trigger_row.tgisinternal
                UNION ALL
                SELECT 'constraint', constraint_row.conname,
                       constraint_row.conrelid::regclass::text
                FROM pg_constraint AS constraint_row
                JOIN pg_namespace AS namespace
                  ON namespace.oid = constraint_row.connamespace
                WHERE namespace.nspname = current_schema()
                UNION ALL
                SELECT 'function', routine.proname,
                       pg_get_function_identity_arguments(routine.oid)
                FROM pg_proc AS routine
                JOIN pg_namespace AS namespace
                  ON namespace.oid = routine.pronamespace
                WHERE namespace.nspname = current_schema()
                ORDER BY kind, object_name, detail
                """
            )
        ).all()
    )


def _migration_revision(connection):
    return connection.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one()


def _assert_account_reconciles(connection, account_id):
    balance, ledger_total = connection.execute(
        text(
            "SELECT account.balance, COALESCE(sum(entry.signed_amount), 0) "
            "FROM accounts AS account LEFT JOIN account_ledger_entries AS entry "
            "ON entry.account_id = account.id WHERE account.id = :account_id "
            "GROUP BY account.id"
        ),
        {"account_id": account_id},
    ).one()
    assert balance == ledger_total


@pytest.fixture
def hardening_downgrade_schema():
    runtime_url = os.environ.get("TEST_DATABASE_URL")
    migration_url = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    test_database_name = os.environ.get("TEST_DATABASE_NAME")
    if not runtime_url or not migration_url:
        pytest.skip("Downgrade integration test requires dedicated PostgreSQL URLs")
    if not test_database_name:
        pytest.fail("Downgrade integration test requires TEST_DATABASE_NAME")

    schema_name = f"hardening_downgrade_{uuid4().hex}"
    if not schema_name.replace("_", "").isalnum():
        pytest.fail("Generated test schema name failed its safety check")

    migration_engine = create_engine(migration_url, connect_args={"connect_timeout": 5})
    runtime_engine = create_engine(
        runtime_url,
        connect_args={
            "connect_timeout": 5,
            "options": f"-csearch_path={schema_name},public",
        },
    )
    schema_migration_engine = None
    schema_created = False

    try:
        with migration_engine.connect() as connection:
            validate_test_database_connection(connection, url=migration_url)
            connection.rollback()
            connection.execute(
                text(
                    f'CREATE SCHEMA "{schema_name}" AUTHORIZATION personal_finance_migrator'
                )
            )
            connection.execute(
                text(f'GRANT USAGE ON SCHEMA "{schema_name}" TO personal_finance_app')
            )
            connection.execute(
                text(
                    f'GRANT USAGE, CREATE ON SCHEMA "{schema_name}" '
                    "TO personal_finance_ledger_owner"
                )
            )
            connection.commit()
            schema_created = True

        _run_schema_migration(schema_name, "upgrade", PRE_HARDENING_REVISION)

        schema_migration_engine = create_engine(
            migration_url,
            connect_args={
                "connect_timeout": 5,
                "options": f"-csearch_path={schema_name},public",
            },
        )
        with schema_migration_engine.begin() as connection:
            validate_test_database_connection(connection, url=migration_url)
            user_id = connection.execute(
                text(
                    "INSERT INTO users "
                    "(email, hashed_password, first_name, last_name) "
                    "VALUES ('downgrade@example.test', 'test-hash', 'Downgrade', "
                    "'Test') RETURNING id"
                )
            ).scalar_one()
            account_id = connection.execute(
                text(
                    "INSERT INTO accounts "
                    "(user_id, account_name, account_type, balance, currency) "
                    "VALUES (:user_id, 'Migration test account', 'checking', "
                    "0, 'USD') RETURNING id"
                ),
                {"user_id": user_id},
            ).scalar_one()
            transaction_id = connection.execute(
                text(
                    "INSERT INTO transactions "
                    "(account_id, amount, transaction_type, description, category, "
                    "transaction_date) VALUES (:account_id, 25, 'expense', "
                    "'Seed transaction', 'test', '2026-01-01') RETURNING id"
                ),
                {"account_id": account_id},
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO account_ledger_entries "
                    "(account_id, entry_type, signed_amount, transaction_id, "
                    "created_by_user_id, description) VALUES (:account_id, "
                    "'transaction', -25, :transaction_id, :user_id, 'Seed posting')"
                ),
                {
                    "account_id": account_id,
                    "transaction_id": transaction_id,
                    "user_id": user_id,
                },
            )

        _run_schema_migration(schema_name, "upgrade", "head")
        yield {
            "account_id": account_id,
            "migration_engine": schema_migration_engine,
            "migration_url": migration_url,
            "runtime_engine": runtime_engine,
            "schema_name": schema_name,
            "user_id": user_id,
        }
    finally:
        runtime_engine.dispose()
        if schema_migration_engine is not None:
            schema_migration_engine.dispose()
        try:
            if schema_created:
                with migration_engine.connect() as connection:
                    validate_test_database_connection(connection, url=migration_url)
                    connection.rollback()
                    connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
                    connection.commit()
        finally:
            migration_engine.dispose()


@pytest.fixture
def migrated_legacy_schema():
    engine = get_runtime_engine()
    if engine.dialect.name != "postgresql":
        pytest.skip("Ledger migration integration tests require PostgreSQL")

    migration_url = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    if not migration_url:
        pytest.fail("Migration integration tests require TEST_MIGRATION_DATABASE_URL")
    migration_engine = create_engine(migration_url)
    connection = migration_engine.connect()
    schema_name = f"ledger_migration_{uuid4().hex}"
    transaction = None

    try:
        validate_test_database_connection(connection, url=migration_url)
        connection.rollback()
        transaction = connection.begin()
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema_name}"')
        connection.exec_driver_sql(
            f'GRANT USAGE ON SCHEMA "{schema_name}" TO personal_finance_app'
        )
        connection.exec_driver_sql(
            f'GRANT USAGE, CREATE ON SCHEMA "{schema_name}" '
            "TO personal_finance_ledger_owner"
        )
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
            hardening_migration.upgrade()

        yield connection
    finally:
        if transaction is not None:
            transaction.rollback()
        connection.close()
        migration_engine.dispose()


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

        assert response.status_code == 201, response.text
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


def test_account_creation_commit_failure_rolls_back_account_and_opening_entry(
    ledger_api,
):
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


def test_account_without_opening_entry_is_rejected_at_commit(migrated_legacy_schema):
    connection = migrated_legacy_schema
    savepoint = connection.begin_nested()
    try:
        connection.execute(
            text(
                "INSERT INTO accounts "
                "(user_id, account_name, account_type, balance, currency) "
                "VALUES (1, 'Missing opening', 'checking', 0, 'USD')"
            )
        )
        with pytest.raises(DBAPIError, match="exactly one opening entry"):
            connection.execute(
                text("SET CONSTRAINTS account_requires_opening_entry IMMEDIATE")
            )
    finally:
        savepoint.rollback()


def test_duplicate_opening_entry_is_rejected(migrated_legacy_schema):
    _assert_rejected(
        migrated_legacy_schema,
        "INSERT INTO account_ledger_entries "
        "(account_id, entry_type, signed_amount, description) "
        "VALUES (10, 'opening_balance', 0, 'Duplicate opening')",
        {},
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
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count()
        == original_entry_count
    )
    assert (
        db.query(Transaction).filter_by(account_id=10).count()
        == original_transaction_count
    )

    listed_accounts = client.get("/accounts/", headers=headers).json()
    assert 10 not in {item["id"] for item in listed_accounts}
    assert client.get("/accounts/10", headers=headers).status_code == 404

    # Archived transaction history remains readable, but cannot be financially
    # changed after the account has been archived.
    assert client.get("/transactions/20", headers=headers).status_code == 200
    assert (
        client.patch(
            "/transactions/20", json={"amount": "510.00"}, headers=headers
        ).status_code
        == 409
    )
    assert client.delete("/transactions/20", headers=headers).status_code == 409
    assert (
        client.post(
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
        ).status_code
        == 404
    )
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
        text(
            "INSERT INTO account_ledger_entries "
            "(account_id, entry_type, signed_amount, created_by_user_id, description) "
            "VALUES (:account_id, 'opening_balance', 0, :user_id, 'Opening')"
        ),
        {"account_id": other_account_id, "user_id": other_user_id},
    )
    opening_counts = db.execute(
        text(
            "SELECT account_id, count(*) FROM account_ledger_entries "
            "WHERE entry_type = 'opening_balance' GROUP BY account_id ORDER BY account_id"
        )
    ).all()
    assert opening_counts == [(10, 1), (11, 1), (12, 1), (13, 1)]

    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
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
    db.execute(text("SET CONSTRAINTS ALL DEFERRED"))

    before_accounts = db.execute(
        text("SELECT id, balance FROM accounts ORDER BY id")
    ).all()
    before_entries = db.execute(
        text(
            "SELECT id, account_id, signed_amount FROM account_ledger_entries ORDER BY id"
        )
    ).all()

    response = client.get("/accounts/reconciliation", headers=headers)

    assert response.status_code == 200
    assert response.json() == []
    assert (
        db.execute(text("SELECT id, balance FROM accounts ORDER BY id")).all()
        == before_accounts
    )
    assert (
        db.execute(
            text(
                "SELECT id, account_id, signed_amount FROM account_ledger_entries ORDER BY id"
            )
        ).all()
        == before_entries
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
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count() == starting_count
    )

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
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count()
        == starting_count + 1
    )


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
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count() == starting_count
    )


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
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count() == original_count
    )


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
    assert (
        db.query(AccountLedgerEntry).filter_by(account_id=10).count() == before_entries
    )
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
    assert (
        client.get(f"/transactions/{transaction_id}", headers=headers).status_code
        == 404
    )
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


def test_transaction_update_commit_failure_rolls_back_transaction_and_ledger(
    ledger_api,
):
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
    assert (
        connection.execute(
            text("SELECT COUNT(*) FROM transactions WHERE voided_at IS NOT NULL")
        ).scalar_one()
        == 0
    )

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


def test_voided_transaction_requires_original_posting_and_reversal(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    savepoint = connection.begin_nested()
    transaction_id = None
    try:
        transaction_id = connection.execute(
            text(
                "INSERT INTO transactions "
                "(account_id, amount, transaction_type, description, category, "
                "transaction_date, voided_at) "
                "VALUES (10, 10, 'income', 'Voided without history', 'test', "
                "'2026-01-04', now()) RETURNING id"
            )
        ).scalar_one()
        with pytest.raises(DBAPIError, match="original and reversed posting history"):
            connection.execute(
                text("SET CONSTRAINTS transaction_ledger_consistency IMMEDIATE")
            )
    finally:
        savepoint.rollback()
    assert transaction_id is not None
    assert (
        connection.execute(
            text("SELECT id FROM transactions WHERE id = :id"),
            {"id": transaction_id},
        ).scalar_one_or_none()
        is None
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

    assert (
        connection.execute(
            text("SELECT COUNT(*) FROM account_ledger_entries")
        ).scalar_one()
        > 0
    )


def test_hardening_downgrade_and_reupgrade_preserve_financial_history(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    before = connection.execute(
        text(
            "SELECT (SELECT count(*) FROM accounts), "
            "(SELECT count(*) FROM transactions), "
            "(SELECT count(*) FROM account_ledger_entries)"
        )
    ).one()
    context = MigrationContext.configure(connection)

    with Operations.context(context):
        hardening_migration.downgrade()

    assert (
        connection.execute(
            text("SELECT to_regclass('active_transaction_postings')")
        ).scalar_one()
        is None
    )
    assert (
        connection.execute(
            text(
                "SELECT condeferrable FROM pg_constraint "
                "WHERE conrelid = 'transactions'::regclass "
                "AND conname = 'transactions_account_id_fkey'"
            )
        ).scalar_one()
        is False
    )
    assert (
        connection.execute(
            text(
                "SELECT (SELECT count(*) FROM accounts), "
                "(SELECT count(*) FROM transactions), "
                "(SELECT count(*) FROM account_ledger_entries)"
            )
        ).one()
        == before
    )
    _assert_rejected(
        connection,
        "UPDATE accounts SET balance = balance + 1 WHERE id = 10",
        {},
    )

    with Operations.context(context):
        hardening_migration.upgrade()

    assert (
        connection.execute(
            text("SELECT count(*) FROM active_transaction_postings")
        ).scalar_one()
        == 3
    )
    assert (
        connection.execute(
            text(
                "SELECT count(*) FROM pg_trigger "
                "WHERE ((tgname = 'active_slot_integrity' "
                "AND tgrelid = 'active_transaction_postings'::regclass) "
                "OR (tgname = 'account_requires_opening_entry' "
                "AND tgrelid = 'accounts'::regclass)) "
                "AND NOT tgisinternal"
            )
        ).scalar_one()
        == 2
    )
    assert (
        connection.execute(
            text(
                "SELECT condeferrable FROM pg_constraint "
                "WHERE conrelid = 'transactions'::regclass "
                "AND conname = 'transactions_account_id_fkey'"
            )
        ).scalar_one()
        is True
    )


def test_failed_hardening_downgrade_leaves_projection_and_history_unchanged(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    before = connection.execute(
        text(
            "SELECT (SELECT count(*) FROM accounts), "
            "(SELECT count(*) FROM transactions), "
            "(SELECT count(*) FROM account_ledger_entries), "
            "(SELECT count(*) FROM active_transaction_postings)"
        )
    ).one()
    savepoint = connection.begin_nested()
    try:
        connection.execute(
            text(
                "UPDATE active_transaction_postings SET ledger_entry_id = NULL "
                "WHERE transaction_id = 20"
            )
        )
        context = MigrationContext.configure(connection)
        with (
            Operations.context(context),
            pytest.raises(RuntimeError, match="unassigned active slot"),
        ):
            hardening_migration.downgrade()
    finally:
        savepoint.rollback()

    after = connection.execute(
        text(
            "SELECT (SELECT count(*) FROM accounts), "
            "(SELECT count(*) FROM transactions), "
            "(SELECT count(*) FROM account_ledger_entries), "
            "(SELECT count(*) FROM active_transaction_postings)"
        )
    ).one()
    assert after == before


def test_downgrade_restores_invoker_permission_and_reupgrade_rehardens_runtime(
    hardening_downgrade_schema,
):
    schema = hardening_downgrade_schema
    migration_engine = schema["migration_engine"]
    runtime_engine = schema["runtime_engine"]
    runtime_url = os.environ["TEST_DATABASE_URL"]
    account_id = schema["account_id"]

    with migration_engine.connect() as connection:
        validate_test_database_connection(
            connection,
            url=schema["migration_url"],
        )
        connection.rollback()
        before_failed_downgrade = _financial_snapshot(connection)
        before_failed_schema = _schema_snapshot(connection)
        before_failed_revision = _migration_revision(connection)
        assert before_failed_revision == HARDENING_REVISION
        connection.rollback()

        savepoint = connection.begin_nested()
        try:
            connection.execute(
                text(
                    "UPDATE active_transaction_postings "
                    "SET ledger_entry_id = NULL WHERE account_id = :account_id"
                ),
                {"account_id": account_id},
            )
            with pytest.raises(RuntimeError, match="unassigned active slot"):
                _run_schema_migration(
                    schema["schema_name"],
                    "downgrade",
                    PRE_HARDENING_REVISION,
                    connection=connection,
                )
        finally:
            if savepoint.is_active:
                savepoint.rollback()
            if connection.in_transaction():
                connection.rollback()

        assert _migration_revision(connection) == before_failed_revision
        assert _schema_snapshot(connection) == before_failed_schema
        assert _financial_snapshot(connection) == before_failed_downgrade
        connection.rollback()

    _run_schema_migration(
        schema["schema_name"],
        "downgrade",
        PRE_HARDENING_REVISION,
    )

    with migration_engine.connect() as connection:
        validate_test_database_connection(
            connection,
            url=schema["migration_url"],
        )
        connection.rollback()
        before_runtime_posting = _financial_snapshot(connection)
        assert _migration_revision(connection) == PRE_HARDENING_REVISION
        assert (
            connection.execute(
                text("SELECT to_regclass('active_transaction_postings')")
            ).scalar_one()
            is None
        )
        assert connection.execute(
            text(
                "SELECT has_column_privilege('personal_finance_app', "
                "current_schema() || '.accounts', 'balance', 'UPDATE')"
            )
        ).scalar_one()
        old_trigger = connection.execute(
            text(
                "SELECT routine.proname, routine.prosecdef "
                "FROM pg_trigger AS trigger_row "
                "JOIN pg_proc AS routine ON routine.oid = trigger_row.tgfoid "
                "WHERE trigger_row.tgname = 'account_ledger_entry_apply_balance' "
                "AND NOT trigger_row.tgisinternal"
            )
        ).one()
        assert old_trigger == ("apply_account_ledger_balance", False)

    with runtime_engine.connect() as connection:
        validate_test_database_connection(connection, url=runtime_url)
        connection.rollback()
        assert connection.execute(text("SELECT current_user")).scalar_one() == (
            "personal_finance_app"
        )
        connection.execute(
            text(
                "INSERT INTO account_ledger_entries "
                "(account_id, entry_type, signed_amount, created_by_user_id, "
                "description) VALUES (:account_id, 'balance_adjustment', 12.34, "
                ":user_id, 'Runtime posting during downgrade')"
            ),
            {"account_id": account_id, "user_id": schema["user_id"]},
        )
        connection.commit()
        downgraded_balance = connection.execute(
            text(
                "SELECT account.balance, sum(entry.signed_amount) "
                "FROM accounts AS account JOIN account_ledger_entries AS entry "
                "ON entry.account_id = account.id WHERE account.id = :account_id "
                "GROUP BY account.id"
            ),
            {"account_id": account_id},
        ).one()
        assert downgraded_balance[0] == downgraded_balance[1]
        assert downgraded_balance[0] == Decimal("-12.66")

    with migration_engine.connect() as connection:
        validate_test_database_connection(
            connection,
            url=schema["migration_url"],
        )
        connection.rollback()
        after_runtime_posting = _financial_snapshot(connection)
    assert after_runtime_posting["users"] == before_runtime_posting["users"]
    assert (
        after_runtime_posting["transactions"] == before_runtime_posting["transactions"]
    )
    assert after_runtime_posting["ledger"][:-1] == before_runtime_posting["ledger"]
    assert (
        len(after_runtime_posting["ledger"])
        == len(before_runtime_posting["ledger"]) + 1
    )

    _run_schema_migration(schema["schema_name"], "upgrade", "head")

    with migration_engine.connect() as connection:
        validate_test_database_connection(
            connection,
            url=schema["migration_url"],
        )
        connection.rollback()
        assert _migration_revision(connection) == HARDENING_REVISION
        assert _financial_snapshot(connection) == after_runtime_posting
        assert (
            connection.execute(
                text("SELECT count(*) FROM active_transaction_postings")
            ).scalar_one()
            == 1
        )
        assert not connection.execute(
            text(
                "SELECT has_column_privilege('personal_finance_app', "
                "current_schema() || '.accounts', 'balance', 'UPDATE')"
            )
        ).scalar_one()
        protected_trigger = connection.execute(
            text(
                "SELECT routine.proname, routine.prosecdef, owner.rolname "
                "FROM pg_trigger AS trigger_row "
                "JOIN pg_proc AS routine ON routine.oid = trigger_row.tgfoid "
                "JOIN pg_roles AS owner ON owner.oid = routine.proowner "
                "WHERE trigger_row.tgname = 'account_ledger_entry_apply_balance' "
                "AND NOT trigger_row.tgisinternal"
            )
        ).one()
        assert protected_trigger == (
            "apply_account_ledger_balance_secure",
            True,
            "personal_finance_ledger_owner",
        )
        _assert_account_reconciles(connection, account_id)

    with runtime_engine.connect() as connection:
        validate_test_database_connection(connection, url=runtime_url)
        connection.rollback()
        assert connection.execute(text("SELECT current_user")).scalar_one() == (
            "personal_finance_app"
        )
        with pytest.raises(DBAPIError):
            connection.execute(
                text(
                    "UPDATE accounts SET balance = balance + 1 WHERE id = :account_id"
                ),
                {"account_id": account_id},
            )
        connection.rollback()

    with runtime_engine.begin() as connection:
        validate_test_database_connection(connection, url=runtime_url)
        connection.execute(
            text(
                "INSERT INTO account_ledger_entries "
                "(account_id, entry_type, signed_amount, created_by_user_id, "
                "description) VALUES (:account_id, 'balance_adjustment', 5.00, "
                ":user_id, 'Runtime posting after re-upgrade')"
            ),
            {"account_id": account_id, "user_id": schema["user_id"]},
        )

    with migration_engine.connect() as connection:
        validate_test_database_connection(
            connection,
            url=schema["migration_url"],
        )
        connection.rollback()
        assert connection.execute(
            text("SELECT balance FROM accounts WHERE id = :account_id"),
            {"account_id": account_id},
        ).scalar_one() == Decimal("-7.66")
        _assert_account_reconciles(connection, account_id)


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

    assert (
        connection.execute(
            text("SELECT voided_at FROM transactions WHERE id = 20")
        ).scalar_one()
        is None
    )


def test_account_archive_downgrade_refuses_to_discard_archive_state(
    migrated_legacy_schema,
):
    connection = migrated_legacy_schema
    context = MigrationContext.configure(connection)
    savepoint = connection.begin_nested()

    try:
        connection.execute(
            text("UPDATE accounts SET archived_at = now() WHERE id = 10")
        )
        with (
            Operations.context(context),
            pytest.raises(DBAPIError, match="archived account history exists"),
        ):
            archive_migration.downgrade()
    finally:
        savepoint.rollback()

    assert (
        connection.execute(
            text("SELECT archived_at FROM accounts WHERE id = 10")
        ).scalar_one()
        is None
    )


def _assert_rejected(connection, statement, parameters):
    savepoint = connection.begin_nested()
    try:
        with pytest.raises(DBAPIError):
            connection.execute(text(statement), parameters)
    finally:
        savepoint.rollback()
