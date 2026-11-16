import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from alembic import command
from personal_finance_api.database import get_db, validate_test_database_connection
from personal_finance_api.main import app
from personal_finance_api.models import (
    Account,
    AccountLedgerEntry,
    Transaction,
    User,
)
from personal_finance_api.security import create_access_token
from personal_finance_api.services.ledger import post_account_entry

ROOT = Path(__file__).parents[1]
TEST_PORT = 5434
SCHEMA_PREFIX = "pfa_concurrency_"
LOCK_TIMEOUT_SECONDS = 8
STATEMENT_TIMEOUT_SECONDS = 15
EVENT_TIMEOUT_SECONDS = 10
BLOCKER_TIMEOUT_SECONDS = 5
FUTURE_TIMEOUT_SECONDS = 25


def _test_database_url() -> URL:
    if os.getenv("APP_ENV") != "test":
        raise RuntimeError("Concurrency tests require APP_ENV=test")

    configured_url = os.getenv("TEST_DATABASE_URL")
    if not configured_url:
        raise RuntimeError("Concurrency tests require TEST_DATABASE_URL")

    url = make_url(configured_url)
    configured_name = os.getenv("TEST_DATABASE_NAME")
    if not configured_name:
        raise RuntimeError("Concurrency tests require TEST_DATABASE_NAME")
    if not url.drivername.startswith("postgresql"):
        raise RuntimeError("Concurrency tests require PostgreSQL")
    if url.host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Concurrency tests require the local Compose test service")
    if url.database != configured_name:
        raise RuntimeError("TEST_DATABASE_URL does not name TEST_DATABASE_NAME")

    # Compose maps the dedicated db-test service to host port 5434. Normalize
    # the URL here because the sample environment has historically used 5433.
    url = url.set(port=TEST_PORT).update_query_dict({"connect_timeout": "5"})

    configured_development_url = os.getenv("DATABASE_URL")
    if configured_development_url:
        development_url = make_url(configured_development_url)
        if url.host == development_url.host and url.port == development_url.port:
            raise RuntimeError(
                "Concurrency tests refuse to use the development PostgreSQL endpoint"
            )
        if url.database == development_url.database:
            raise RuntimeError(
                "Concurrency tests refuse to use the development database"
            )

    if url.port != TEST_PORT:
        raise RuntimeError("Concurrency tests must use the Compose db-test port")
    return url


def _test_migration_database_url() -> URL:
    configured_url = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not configured_url:
        raise RuntimeError("Concurrency tests require TEST_MIGRATION_DATABASE_URL")
    url = make_url(configured_url)
    configured_name = os.getenv("TEST_DATABASE_NAME")
    if not configured_name:
        raise RuntimeError("Concurrency tests require TEST_DATABASE_NAME")
    if (
        not url.drivername.startswith("postgresql")
        or url.host not in {"localhost", "127.0.0.1", "::1"}
        or url.database != configured_name
    ):
        raise RuntimeError(
            "TEST_MIGRATION_DATABASE_URL must target the local Compose test database"
        )
    url = url.set(port=TEST_PORT).update_query_dict({"connect_timeout": "5"})
    if url.port != TEST_PORT:
        raise RuntimeError("Migration tests must use the Compose db-test port")
    return url


def _public_catalog_snapshot(connection) -> tuple[tuple, ...]:
    objects = connection.execute(
        text(
            """
            SELECT 'relation' AS kind, c.relname AS name, c.relkind::text AS detail
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
            UNION ALL
            SELECT 'index', c.relname, t.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            JOIN pg_index AS i ON i.indexrelid = c.oid
            JOIN pg_class AS t ON t.oid = i.indrelid
            WHERE n.nspname = 'public'
            UNION ALL
            SELECT 'function', p.proname,
                   pg_get_function_identity_arguments(p.oid)
            FROM pg_proc AS p
            JOIN pg_namespace AS n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public'
            UNION ALL
            SELECT 'trigger', t.tgname, c.relname
            FROM pg_trigger AS t
            JOIN pg_class AS c ON c.oid = t.tgrelid
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND NOT t.tgisinternal
            """
        )
    ).all()
    version_table = connection.execute(
        text("SELECT to_regclass('public.alembic_version')")
    ).scalar_one()
    version_rows = ()
    if version_table is not None:
        version_rows = tuple(
            connection.execute(
                text(
                    "SELECT version_num FROM public.alembic_version ORDER BY version_num"
                )
            ).scalars()
        )
    return tuple(sorted(objects)) + (("public-alembic-version", version_rows),)


def _upgrade_schema_with_alembic(schema_name: str, target_url: URL) -> tuple[str, ...]:
    original_pgoptions = os.environ.get("PGOPTIONS")
    original_app_env = os.environ.get("APP_ENV")
    original_test_url = os.environ.get("TEST_DATABASE_URL")
    original_test_migration_url = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    observed_schemas: list[str] = []
    os.environ["APP_ENV"] = "test"
    os.environ["TEST_MIGRATION_DATABASE_URL"] = target_url.render_as_string(
        hide_password=False
    )
    # Exclude public while Alembic runs. If public is on the search path,
    # Alembic may discover and reuse its existing alembic_version table.
    os.environ["PGOPTIONS"] = f"-csearch_path={schema_name}"

    try:
        config = Config(str(ROOT / "alembic.ini"))
        command.upgrade(config, "head")
        verification_engine = create_engine(target_url)
        try:
            with verification_engine.connect() as connection:
                validate_test_database_connection(
                    connection,
                    url=target_url.render_as_string(hide_password=False),
                )
                connection.rollback()
                observed_schemas.append(
                    connection.execute(text("SELECT current_schema()")).scalar_one()
                )
        finally:
            verification_engine.dispose()
    finally:
        if original_pgoptions is None:
            os.environ.pop("PGOPTIONS", None)
        else:
            os.environ["PGOPTIONS"] = original_pgoptions
        if original_app_env is None:
            os.environ.pop("APP_ENV", None)
        else:
            os.environ["APP_ENV"] = original_app_env
        if original_test_url is None:
            os.environ.pop("TEST_DATABASE_URL", None)
        else:
            os.environ["TEST_DATABASE_URL"] = original_test_url
        if original_test_migration_url is None:
            os.environ.pop("TEST_MIGRATION_DATABASE_URL", None)
        else:
            os.environ["TEST_MIGRATION_DATABASE_URL"] = original_test_migration_url

    return tuple(observed_schemas)


@dataclass
class ConcurrencyDatabase:
    engine: Engine
    migration_engine: Engine
    session_factory: sessionmaker
    schema_name: str
    user_id: int
    token: str
    backend_pids: dict[str, int] = field(default_factory=dict)
    pid_events: dict[str, threading.Event] = field(default_factory=dict)
    registry_lock: threading.Lock = field(default_factory=threading.Lock)
    active_gates: list["AccountLockGate"] = field(default_factory=list)

    def set_backend_pid(self, worker_name: str, backend_pid: int) -> None:
        with self.registry_lock:
            self.backend_pids[worker_name] = backend_pid
            self.pid_events.setdefault(worker_name, threading.Event()).set()

    def wait_for_backend_pid(self, worker_name: str) -> int:
        with self.registry_lock:
            ready = self.pid_events.setdefault(worker_name, threading.Event())
        if not ready.wait(EVENT_TIMEOUT_SECONDS):
            raise TimeoutError(
                f"Worker {worker_name} did not open a PostgreSQL connection"
            )
        with self.registry_lock:
            return self.backend_pids[worker_name]

    def reset_worker_connections(self) -> None:
        with self.registry_lock:
            self.backend_pids.clear()
            self.pid_events.clear()


@pytest.fixture(scope="module")
def concurrency_database():
    test_url = _test_database_url()
    migration_url = _test_migration_database_url()
    admin_engine = create_engine(
        migration_url,
        pool_size=6,
        max_overflow=0,
        pool_timeout=5,
    )
    schema_name = f"{SCHEMA_PREFIX}{uuid.uuid4().hex}"
    if not re.fullmatch(r"pfa_concurrency_[0-9a-f]{32}", schema_name):
        raise RuntimeError("Generated schema name failed its safety check")

    schema_created = False
    schema_engine = None
    original_overrides = dict(app.dependency_overrides)
    failures: list[BaseException] = []
    active_context = None

    try:
        with admin_engine.connect() as connection:
            validate_test_database_connection(
                connection,
                url=migration_url.render_as_string(hide_password=False),
            )
            connection.rollback()
            before_public = _public_catalog_snapshot(connection)
            connection.exec_driver_sql(
                f'CREATE SCHEMA "{schema_name}" AUTHORIZATION personal_finance_migrator'
            )
            connection.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{schema_name}" TO personal_finance_app'
            )
            connection.exec_driver_sql(
                f'GRANT USAGE, CREATE ON SCHEMA "{schema_name}" '
                "TO personal_finance_ledger_owner"
            )
            connection.commit()
            schema_created = True

        migration_schemas = _upgrade_schema_with_alembic(schema_name, migration_url)
        if not migration_schemas or any(
            schema != schema_name for schema in migration_schemas
        ):
            raise AssertionError(
                "Alembic migration connections did not use the isolated schema"
            )

        schema_engine = create_engine(
            test_url,
            connect_args={"options": f"-csearch_path={schema_name},public"},
            pool_size=6,
            max_overflow=0,
            pool_timeout=5,
        )
        sessions = sessionmaker(
            bind=schema_engine,
            autoflush=False,
            expire_on_commit=False,
        )

        with schema_engine.connect() as connection:
            validate_test_database_connection(
                connection,
                url=test_url.render_as_string(hide_password=False),
            )
            connection.rollback()
            current_schema = connection.execute(
                text("SELECT current_schema()")
            ).scalar_one()
            assert current_schema == schema_name

        # Migration metadata checks use the migration login. The runtime role
        # intentionally has no SELECT grant on alembic_version.
        with admin_engine.connect() as connection:
            version_schema = connection.execute(
                text(
                    """
                    SELECT namespace.nspname
                    FROM pg_class AS relation
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE relation.relname = 'alembic_version'
                      AND relation.relkind = 'r'
                      AND namespace.nspname = :schema_name
                    """
                ),
                {"schema_name": schema_name},
            ).scalar_one()
            assert version_schema == schema_name
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema_name}".alembic_version')
            ).scalar_one()
            assert version == "e95c4d1a7f30"

            required_tables = {
                "users",
                "accounts",
                "transactions",
                "account_ledger_entries",
                "active_transaction_postings",
                "alembic_version",
            }
            actual_tables = set(
                connection.execute(
                    text(
                        """
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = :schema_name
                        """
                    ),
                    {"schema_name": schema_name},
                ).scalars()
            )
            assert required_tables <= actual_tables

        with admin_engine.connect() as connection:
            after_public = _public_catalog_snapshot(connection)
        assert before_public == after_public, "Alembic changed objects in public"

        with sessions.begin() as session:
            user = User(
                email=f"concurrency-{uuid.uuid4().hex}@example.test",
                hashed_password="test-only-hash",
                first_name="Concurrency",
                last_name="Test",
            )
            session.add(user)
            session.flush()
            user_id = user.id

        context = ConcurrencyDatabase(
            engine=schema_engine,
            migration_engine=admin_engine,
            session_factory=sessions,
            schema_name=schema_name,
            user_id=user_id,
            token=create_access_token({"sub": str(user_id)}),
        )
        active_context = context

        def override_get_db(request: Request):
            worker_name = request.headers.get("x-concurrency-worker", "unlabeled")
            session = sessions()
            try:
                connection = session.connection()
                connection.info["concurrency_worker"] = worker_name
                session.execute(
                    text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_SECONDS}s'")
                )
                session.execute(
                    text(
                        f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_SECONDS}s'"
                    )
                )
                backend_pid = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                context.set_backend_pid(worker_name, backend_pid)
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_get_db
        yield context
    except BaseException as error:  # noqa: BLE001 - preserve test and cleanup failures
        failures.append(error)
    finally:
        if active_context is not None:
            for gate in active_context.active_gates:
                gate.release.set()

        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)

        if schema_engine is not None:
            try:
                schema_engine.dispose()
            except BaseException as error:  # noqa: BLE001 - report cleanup failure
                failures.append(error)

        if schema_created:
            try:
                with admin_engine.begin() as connection:
                    connection.exec_driver_sql(f'DROP SCHEMA "{schema_name}" CASCADE')
            except BaseException as error:  # noqa: BLE001 - report cleanup failure
                failures.append(error)

        try:
            admin_engine.dispose()
        except BaseException as error:  # noqa: BLE001 - report cleanup failure
            failures.append(error)

    if failures:
        if len(failures) == 1:
            raise failures[0]
        raise BaseExceptionGroup("Concurrency fixture or cleanup failures", failures)


def seed_account(
    database: ConcurrencyDatabase,
    *,
    balance: str = "1000.00",
) -> int:
    with database.session_factory.begin() as session:
        account = Account(
            user_id=database.user_id,
            account_name=f"Race account {uuid.uuid4().hex[:8]}",
            account_type="checking",
            currency="USD",
        )
        session.add(account)
        session.flush()
        post_account_entry(
            session,
            account_id=account.id,
            entry_type="opening_balance",
            signed_amount=Decimal(balance),
            created_by_user_id=database.user_id,
            description="Concurrency test opening balance",
        )
        return account.id


def seed_transaction(
    database: ConcurrencyDatabase,
    account_id: int,
    *,
    amount: str,
    transaction_type: str,
) -> int:
    with database.session_factory.begin() as session:
        transaction = Transaction(
            account_id=account_id,
            amount=Decimal(amount),
            transaction_type=transaction_type,
            description="Concurrency test transaction",
            category="general",
            transaction_date=date(2026, 11, 14),
        )
        session.add(transaction)
        session.flush()
        signed_amount = Decimal(amount)
        if transaction_type == "expense":
            signed_amount = -signed_amount
        post_account_entry(
            session,
            account_id=account_id,
            entry_type="transaction",
            signed_amount=signed_amount,
            created_by_user_id=database.user_id,
            description="Concurrency test transaction posting",
            transaction_id=transaction.id,
        )
        return transaction.id


def request_as_worker(
    database: ConcurrencyDatabase,
    worker_name: str,
    method: str,
    path: str,
    *,
    payload: dict | None = None,
):
    with TestClient(app) as client:
        return client.request(
            method,
            path,
            json=payload,
            headers={
                "Authorization": f"Bearer {database.token}",
                "X-Concurrency-Worker": worker_name,
            },
        )


def is_account_for_update(statement: str) -> bool:
    normalized = statement.upper()
    return "FROM ACCOUNTS" in normalized and "FOR UPDATE" in normalized


def is_slot_lock_statement(statement: str) -> bool:
    return "LOCK_ACTIVE_TRANSACTION_POSTING" in statement.upper()


def is_transaction_insert(statement: str) -> bool:
    return "INSERT INTO TRANSACTIONS" in statement.upper()


def is_ledger_insert(statement: str) -> bool:
    return "INSERT INTO ACCOUNT_LEDGER_ENTRIES" in statement.upper()


class AccountLockGate:
    def __init__(self, engine: Engine, holder: str, waiter: str):
        self.engine = engine
        self.holder = holder
        self.waiter = waiter
        self.holder_locked = threading.Event()
        self.waiter_attempting = threading.Event()
        self.release = threading.Event()
        self._holder_paused = False
        self._guard = threading.Lock()

    def before_cursor_execute(
        self, connection, _cursor, statement, _parameters, _context, _many
    ):
        if connection.info.get("concurrency_worker") == self.waiter and (
            is_account_for_update(statement)
            or is_slot_lock_statement(statement)
            or is_transaction_insert(statement)
            or is_ledger_insert(statement)
        ):
            self.waiter_attempting.set()

    def after_cursor_execute(
        self, connection, _cursor, statement, _parameters, _context, _many
    ):
        if connection.info.get("concurrency_worker") != self.holder or not (
            is_account_for_update(statement) or is_ledger_insert(statement)
        ):
            return
        with self._guard:
            if self._holder_paused:
                return
            self._holder_paused = True
        self.holder_locked.set()
        if not self.release.wait(EVENT_TIMEOUT_SECONDS):
            raise TimeoutError("Lock holder was not released by the test coordinator")

    def install(self) -> None:
        event.listen(self.engine, "before_cursor_execute", self.before_cursor_execute)
        event.listen(self.engine, "after_cursor_execute", self.after_cursor_execute)

    def remove(self) -> None:
        event.remove(self.engine, "before_cursor_execute", self.before_cursor_execute)
        event.remove(self.engine, "after_cursor_execute", self.after_cursor_execute)


def _wait_until_blocked(
    database: ConcurrencyDatabase,
    *,
    waiter_pid: int,
    holder_pid: int,
) -> None:
    deadline = time.monotonic() + BLOCKER_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        with database.migration_engine.connect() as connection:
            blockers = connection.execute(
                text("SELECT pg_blocking_pids(:pid)"),
                {"pid": waiter_pid},
            ).scalar_one()
        if holder_pid in blockers:
            return
        threading.Event().wait(min(0.02, max(0, deadline - time.monotonic())))
    raise AssertionError(
        f"PostgreSQL did not report worker {waiter_pid} blocked by {holder_pid}"
    )


def run_serialized_race(
    database: ConcurrencyDatabase,
    holder_operation: Callable[[], object],
    waiter_operation: Callable[[], object],
):
    gate = AccountLockGate(database.engine, "holder", "waiter")
    database.active_gates.append(gate)
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pfa-race")
    futures: list[Future] = []
    results = []
    failures: list[Exception] = []

    try:
        gate.install()
        database.reset_worker_connections()
        futures.append(executor.submit(holder_operation))
        if not gate.holder_locked.wait(EVENT_TIMEOUT_SECONDS):
            raise TimeoutError("First worker did not acquire the account lock")

        futures.append(executor.submit(waiter_operation))
        if not gate.waiter_attempting.wait(EVENT_TIMEOUT_SECONDS):
            raise TimeoutError("Second worker did not issue its account lock query")

        holder_pid = database.wait_for_backend_pid("holder")
        waiter_pid = database.wait_for_backend_pid("waiter")
        if holder_pid == waiter_pid:
            raise AssertionError(
                "Concurrent workers reused the same PostgreSQL connection"
            )
        _wait_until_blocked(
            database,
            waiter_pid=waiter_pid,
            holder_pid=holder_pid,
        )
    except BaseException as error:  # noqa: BLE001 - aggregate worker failures
        failures.append(error)
    finally:
        gate.release.set()
        done, not_done = wait(futures, timeout=FUTURE_TIMEOUT_SECONDS)
        if not_done:
            failures.append(
                TimeoutError(f"{len(not_done)} concurrency worker(s) did not finish")
            )
        for future in futures:
            if future not in done:
                continue
            try:
                results.append(future.result())
            except BaseException as error:  # noqa: BLE001 - aggregate worker failures
                failures.append(error)
        for future in not_done:
            future.cancel()
        try:
            gate.remove()
        except BaseException as error:  # noqa: BLE001 - report gate cleanup failure
            failures.append(error)
        try:
            executor.shutdown(wait=True, cancel_futures=True)
        except BaseException as error:  # noqa: BLE001 - report executor cleanup failure
            failures.append(error)
        try:
            database.active_gates.remove(gate)
        except ValueError as error:
            failures.append(error)

    if failures:
        if len(failures) == 1:
            raise failures[0]
        raise ExceptionGroup("Concurrent worker failures", failures)
    return results


def database_state(database: ConcurrencyDatabase, account_id: int) -> dict:
    with database.session_factory() as session:
        account = session.query(Account).filter_by(id=account_id).one()
        entries = (
            session.query(AccountLedgerEntry)
            .filter_by(account_id=account_id)
            .order_by(AccountLedgerEntry.id)
            .all()
        )
        transactions = (
            session.query(Transaction)
            .filter_by(account_id=account_id)
            .order_by(Transaction.id)
            .all()
        )
        ledger_total = sum((entry.signed_amount for entry in entries), start=0)
        assert account.balance == ledger_total
    with database.migration_engine.connect() as connection:
        slot_rows = connection.execute(
            text(
                "SELECT transaction_id, account_id, ledger_entry_id "
                f'FROM "{database.schema_name}".active_transaction_postings '
                "WHERE account_id = :account_id ORDER BY transaction_id"
            ),
            {"account_id": account_id},
        ).all()
        return {
            "account": account,
            "entries": entries,
            "transactions": transactions,
            "ledger_total": ledger_total,
            "active_slots": slot_rows,
        }


def transaction_payload(account_id: int, amount: str, transaction_type: str) -> dict:
    return {
        "account_id": account_id,
        "amount": amount,
        "transaction_type": transaction_type,
        "description": "Concurrent posting",
        "category": "general",
        "transaction_date": "2026-11-14",
    }


def test_concurrent_transaction_creates_preserve_all_signed_postings(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "POST",
            "/transactions/",
            payload=transaction_payload(account_id, "100.00", "income"),
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "POST",
            "/transactions/",
            payload=transaction_payload(account_id, "35.00", "expense"),
        ),
    )

    assert [response.status_code for response in responses] == [201, 201]
    state = database_state(database, account_id)
    assert len(state["transactions"]) == 2
    postings = [
        entry for entry in state["entries"] if entry.entry_type == "transaction"
    ]
    assert len(postings) == 2
    assert sorted(entry.signed_amount for entry in postings) == [
        Decimal("-35.00"),
        Decimal("100.00"),
    ]
    assert state["account"].balance == Decimal("1065.00")


def test_runtime_role_permissions_and_server_default_opening_balance(
    concurrency_database, monkeypatch
):
    database = concurrency_database
    from personal_finance_api.routes import accounts as account_routes

    observed_pre_opening_balance = []
    original_post = account_routes.post_account_entry

    def inspect_before_opening_post(session, **kwargs):
        observed_pre_opening_balance.append(
            session.execute(
                text("SELECT balance FROM accounts WHERE id = :account_id"),
                {"account_id": kwargs["account_id"]},
            ).scalar_one()
        )
        return original_post(session, **kwargs)

    monkeypatch.setattr(
        account_routes, "post_account_entry", inspect_before_opening_post
    )
    response = request_as_worker(
        database,
        "runtime-account-create",
        "POST",
        "/accounts/",
        payload={
            "account_name": "Restricted runtime account",
            "account_type": "checking",
            "balance": "73.25",
            "currency": "USD",
        },
    )
    assert response.status_code == 201
    assert observed_pre_opening_balance == [Decimal("0.00")]
    account_id = response.json()["id"]
    state = database_state(database, account_id)
    assert state["account"].balance == Decimal("73.25")
    assert sum(entry.entry_type == "opening_balance" for entry in state["entries"]) == 1

    with database.session_factory() as session:
        try:
            with pytest.raises(DBAPIError):
                session.execute(
                    text("UPDATE accounts SET balance = balance + 1 WHERE id = :id"),
                    {"id": account_id},
                )
        finally:
            session.rollback()

    with database.migration_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT pg_has_role('personal_finance_app', "
                    "'personal_finance_ledger_owner', 'MEMBER')"
                )
            ).scalar_one()
            is False
        )
        assert (
            connection.execute(
                text(
                    "SELECT has_schema_privilege('personal_finance_app', "
                    ":schema_name, 'CREATE')"
                ),
                {"schema_name": database.schema_name},
            ).scalar_one()
            is False
        )
        assert (
            connection.execute(
                text(
                    "SELECT has_column_privilege('personal_finance_app', "
                    ":accounts, 'balance', 'INSERT')"
                ),
                {"accounts": f"{database.schema_name}.accounts"},
            ).scalar_one()
            is False
        )
        assert (
            connection.execute(
                text(
                    "SELECT has_column_privilege('personal_finance_app', "
                    ":accounts, 'balance', 'UPDATE')"
                ),
                {"accounts": f"{database.schema_name}.accounts"},
            ).scalar_one()
            is False
        )
        assert (
            connection.execute(
                text(
                    "SELECT has_column_privilege('personal_finance_ledger_owner', "
                    ":accounts, 'balance', 'UPDATE')"
                ),
                {"accounts": f"{database.schema_name}.accounts"},
            ).scalar_one()
            is True
        )
        assert (
            connection.execute(
                text(
                    "SELECT has_table_privilege('personal_finance_ledger_owner', "
                    ":accounts, 'UPDATE')"
                ),
                {"accounts": f"{database.schema_name}.accounts"},
            ).scalar_one()
            is False
        )
        membership = connection.execute(
            text(
                "SELECT membership.inherit_option, membership.set_option, "
                "membership.admin_option "
                "FROM pg_auth_members AS membership "
                "JOIN pg_roles AS granted ON granted.oid = membership.roleid "
                "JOIN pg_roles AS member ON member.oid = membership.member "
                "WHERE granted.rolname = 'personal_finance_ledger_owner' "
                "AND member.rolname = 'personal_finance_migrator'"
            )
        ).one()
        assert tuple(membership) == (False, True, False)
        function_owner = connection.execute(
            text(
                "SELECT owner.rolname FROM pg_proc AS function "
                "JOIN pg_namespace AS namespace ON namespace.oid = function.pronamespace "
                "JOIN pg_roles AS owner ON owner.oid = function.proowner "
                "WHERE namespace.nspname = :schema_name "
                "AND function.proname = 'apply_account_ledger_balance_secure'"
            ),
            {"schema_name": database.schema_name},
        ).scalar_one()
        assert function_owner == "personal_finance_ledger_owner"


def test_concurrent_different_target_transaction_patches_re_read_committed_state(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)
    transaction_id = seed_transaction(
        database,
        account_id,
        amount="100.00",
        transaction_type="expense",
    )

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "PATCH",
            f"/transactions/{transaction_id}",
            payload={"amount": "60.00"},
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "PATCH",
            f"/transactions/{transaction_id}",
            payload={"amount": "40.00"},
        ),
    )

    assert [response.status_code for response in responses] == [200, 200]
    state = database_state(database, account_id)
    transaction = state["transactions"][0]
    assert transaction.id == transaction_id
    assert transaction.amount == Decimal("40.00")
    history = [
        entry for entry in state["entries"] if entry.transaction_id == transaction_id
    ]
    assert [entry.entry_type for entry in history] == [
        "transaction",
        "reversal",
        "transaction",
        "reversal",
        "transaction",
    ]
    assert [entry.signed_amount for entry in history] == [
        Decimal("-100.00"),
        Decimal("100.00"),
        Decimal("-60.00"),
        Decimal("60.00"),
        Decimal("-40.00"),
    ]
    assert history[1].reverses_entry_id == history[0].id
    assert history[3].reverses_entry_id == history[2].id
    assert (
        len(
            {
                entry.reverses_entry_id
                for entry in history
                if entry.entry_type == "reversal"
            }
        )
        == 2
    )
    assert state["account"].balance == Decimal("960.00")


def test_concurrent_same_target_transaction_patches_do_not_duplicate_postings(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)
    transaction_id = seed_transaction(
        database,
        account_id,
        amount="100.00",
        transaction_type="expense",
    )

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "PATCH",
            f"/transactions/{transaction_id}",
            payload={"amount": "60.00"},
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "PATCH",
            f"/transactions/{transaction_id}",
            payload={"amount": "60.00"},
        ),
    )

    assert [response.status_code for response in responses] == [200, 200]
    state = database_state(database, account_id)
    history = [
        entry for entry in state["entries"] if entry.transaction_id == transaction_id
    ]
    assert [entry.entry_type for entry in history] == [
        "transaction",
        "reversal",
        "transaction",
    ]
    assert sum(entry.entry_type == "reversal" for entry in history) == 1
    assert state["transactions"][0].amount == Decimal("60.00")
    assert state["account"].balance == Decimal("940.00")


def test_concurrent_transaction_deletes_create_only_one_reversal(concurrency_database):
    database = concurrency_database
    account_id = seed_account(database)
    transaction_id = seed_transaction(
        database,
        account_id,
        amount="100.00",
        transaction_type="expense",
    )

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "DELETE",
            f"/transactions/{transaction_id}",
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "DELETE",
            f"/transactions/{transaction_id}",
        ),
    )

    assert sorted(response.status_code for response in responses) == [204, 404]
    state = database_state(database, account_id)
    assert len(state["transactions"]) == 1
    assert state["transactions"][0].voided_at is not None
    history = [
        entry for entry in state["entries"] if entry.transaction_id == transaction_id
    ]
    assert [entry.entry_type for entry in history] == ["transaction", "reversal"]
    assert history[1].signed_amount == -history[0].signed_amount
    assert history[1].reverses_entry_id == history[0].id
    assert state["account"].balance == Decimal("1000.00")


def test_concurrent_balance_patches_preserve_target_balance_semantics(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "PATCH",
            f"/accounts/{account_id}",
            payload={"balance": "1200.00"},
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "PATCH",
            f"/accounts/{account_id}",
            payload={"balance": "800.00"},
        ),
    )

    assert [response.status_code for response in responses] == [200, 200]
    state = database_state(database, account_id)
    adjustments = [
        entry for entry in state["entries"] if entry.entry_type == "balance_adjustment"
    ]
    assert [entry.signed_amount for entry in adjustments] == [
        Decimal("200.00"),
        Decimal("-400.00"),
    ]
    assert state["account"].balance == Decimal("800.00")
    assert state["ledger_total"] == Decimal("800.00")


def test_account_archive_racing_with_transaction_creation_rejects_posting(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)
    before = database_state(database, account_id)

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "DELETE",
            f"/accounts/{account_id}",
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "POST",
            "/transactions/",
            payload=transaction_payload(account_id, "25.00", "income"),
        ),
    )

    assert [response.status_code for response in responses] == [204, 404]
    after = database_state(database, account_id)
    assert after["account"].archived_at is not None
    assert after["account"].balance == before["account"].balance
    assert len(after["transactions"]) == len(before["transactions"]) == 0
    assert [entry.id for entry in after["entries"]] == [
        entry.id for entry in before["entries"]
    ]


def test_transaction_creation_winning_archive_race_preserves_posting(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "POST",
            "/transactions/",
            payload=transaction_payload(account_id, "25.00", "income"),
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "DELETE",
            f"/accounts/{account_id}",
        ),
    )

    assert [response.status_code for response in responses] == [201, 204]
    state = database_state(database, account_id)
    assert state["account"].archived_at is not None
    assert len(state["transactions"]) == 1
    assert (
        len([entry for entry in state["entries"] if entry.entry_type == "transaction"])
        == 1
    )
    assert state["account"].balance == Decimal("1025.00")


def test_account_archive_racing_with_transaction_update_rejects_mutation(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)
    transaction_id = seed_transaction(
        database,
        account_id,
        amount="100.00",
        transaction_type="expense",
    )
    before = database_state(database, account_id)

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "DELETE",
            f"/accounts/{account_id}",
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "PATCH",
            f"/transactions/{transaction_id}",
            payload={"amount": "60.00"},
        ),
    )

    assert [response.status_code for response in responses] == [204, 409]
    after = database_state(database, account_id)
    transaction = after["transactions"][0]
    assert transaction.id == transaction_id
    assert transaction.amount == Decimal("100.00")
    assert transaction.voided_at is None
    assert after["account"].archived_at is not None
    assert [entry.id for entry in after["entries"]] == [
        entry.id for entry in before["entries"]
    ]
    assert after["account"].balance == before["account"].balance


def test_transaction_update_winning_archive_race_preserves_posting_history(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)
    transaction_id = seed_transaction(
        database,
        account_id,
        amount="100.00",
        transaction_type="expense",
    )

    responses = run_serialized_race(
        database,
        lambda: request_as_worker(
            database,
            "holder",
            "PATCH",
            f"/transactions/{transaction_id}",
            payload={"amount": "60.00"},
        ),
        lambda: request_as_worker(
            database,
            "waiter",
            "DELETE",
            f"/accounts/{account_id}",
        ),
    )

    assert [response.status_code for response in responses] == [200, 204]
    state = database_state(database, account_id)
    assert state["account"].archived_at is not None
    assert state["transactions"][0].amount == Decimal("60.00")
    history = [
        entry for entry in state["entries"] if entry.transaction_id == transaction_id
    ]
    assert [entry.entry_type for entry in history] == [
        "transaction",
        "reversal",
        "transaction",
    ]
    assert [entry.signed_amount for entry in history] == [
        Decimal("-100.00"),
        Decimal("100.00"),
        Decimal("-60.00"),
    ]
    assert state["account"].balance == Decimal("940.00")


def test_repeatable_read_direct_postings_serialize_on_unique_active_slot(
    concurrency_database,
):
    database = concurrency_database
    account_id = seed_account(database)
    transaction_id = seed_transaction(
        database,
        account_id,
        amount="100.00",
        transaction_type="expense",
    )
    posting = next(
        entry
        for entry in database_state(database, account_id)["entries"]
        if entry.transaction_id == transaction_id and entry.entry_type == "transaction"
    )

    coordinator = database.migration_engine.connect()
    coordinator_transaction = coordinator.begin()
    coordinator.execute(
        text(
            f'SELECT id FROM "{database.schema_name}".accounts '
            "WHERE id = :account_id FOR UPDATE"
        ),
        {"account_id": account_id},
    ).one()
    coordinator_pid = coordinator.execute(text("SELECT pg_backend_pid()")).scalar_one()
    first_ready = threading.Event()
    second_ready = threading.Event()
    database.reset_worker_connections()
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pfa-slot-race")
    first_future = None
    second_future = None

    def first_replacement():
        session = database.session_factory()
        try:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            session.execute(
                text("SELECT amount FROM transactions WHERE id = :transaction_id"),
                {"transaction_id": transaction_id},
            )
            backend_pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            database.set_backend_pid("slot-holder", backend_pid)
            first_ready.set()
            session.execute(
                text(
                    "INSERT INTO account_ledger_entries "
                    "(account_id, entry_type, signed_amount, transaction_id, "
                    "reverses_entry_id, created_by_user_id, description) "
                    "VALUES (:account_id, 'reversal', 100, :transaction_id, "
                    ":posting_id, :user_id, 'Concurrency replacement reversal')"
                ),
                {
                    "account_id": account_id,
                    "transaction_id": transaction_id,
                    "posting_id": posting.id,
                    "user_id": database.user_id,
                },
            )
            session.execute(
                text("UPDATE transactions SET amount = 60 WHERE id = :transaction_id"),
                {"transaction_id": transaction_id},
            )
            replacement_id = session.execute(
                text(
                    "INSERT INTO account_ledger_entries "
                    "(account_id, entry_type, signed_amount, transaction_id, "
                    "created_by_user_id, description) "
                    "VALUES (:account_id, 'transaction', -60, :transaction_id, "
                    ":user_id, 'Concurrency replacement posting') RETURNING id"
                ),
                {
                    "account_id": account_id,
                    "transaction_id": transaction_id,
                    "user_id": database.user_id,
                },
            ).scalar_one()
            session.commit()
            return replacement_id
        finally:
            session.close()

    def competing_posting():
        session = database.session_factory()
        try:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            stale_amount = session.execute(
                text("SELECT amount FROM transactions WHERE id = :transaction_id"),
                {"transaction_id": transaction_id},
            ).scalar_one()
            assert stale_amount == Decimal("100.00")
            backend_pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            database.set_backend_pid("slot-waiter", backend_pid)
            second_ready.set()
            try:
                session.execute(
                    text(
                        "INSERT INTO account_ledger_entries "
                        "(account_id, entry_type, signed_amount, transaction_id, "
                        "created_by_user_id, description) "
                        "VALUES (:account_id, 'transaction', -40, :transaction_id, "
                        ":user_id, 'Competing stale-snapshot posting')"
                    ),
                    {
                        "account_id": account_id,
                        "transaction_id": transaction_id,
                        "user_id": database.user_id,
                    },
                )
            except DBAPIError as error:
                sqlstate = getattr(error.orig, "sqlstate", None)
                session.rollback()
                return sqlstate, True
            try:
                session.commit()
            except DBAPIError as error:
                sqlstate = getattr(error.orig, "sqlstate", None)
                session.rollback()
                return sqlstate, True
            return None, False
        finally:
            session.close()

    failures: list[BaseException] = []
    replacement_id = None
    try:
        first_future = executor.submit(first_replacement)
        if not first_ready.wait(EVENT_TIMEOUT_SECONDS):
            raise TimeoutError("First direct-SQL worker did not start")
        first_pid = database.wait_for_backend_pid("slot-holder")
        _wait_until_blocked(
            database,
            waiter_pid=first_pid,
            holder_pid=coordinator_pid,
        )

        second_future = executor.submit(competing_posting)
        if not second_ready.wait(EVENT_TIMEOUT_SECONDS):
            raise TimeoutError("Second direct-SQL worker did not start")
        second_pid = database.wait_for_backend_pid("slot-waiter")
        _wait_until_blocked(
            database,
            waiter_pid=second_pid,
            holder_pid=first_pid,
        )

        # Session 1 is waiting on the coordinator's account lock. Session 2 is
        # blocked by Session 1 before it reaches the account-lock query, so this
        # observation isolates the active-slot unique-index arbitration.
        with database.migration_engine.connect() as observer:
            first_blockers = observer.execute(
                text("SELECT pg_blocking_pids(:pid)"), {"pid": first_pid}
            ).scalar_one()
            second_blockers = observer.execute(
                text("SELECT pg_blocking_pids(:pid)"), {"pid": second_pid}
            ).scalar_one()
        assert coordinator_pid in first_blockers
        assert first_pid in second_blockers
        assert coordinator_pid not in second_blockers

        coordinator_transaction.commit()
        replacement_id = first_future.result(timeout=FUTURE_TIMEOUT_SECONDS)
        sqlstate, posting_rejected = second_future.result(
            timeout=FUTURE_TIMEOUT_SECONDS
        )
        assert sqlstate == "23505"
        assert posting_rejected is True
    except BaseException as error:  # noqa: BLE001 - report only after cleanup
        failures.append(error)
    finally:
        if coordinator_transaction.is_active:
            try:
                coordinator_transaction.rollback()
            except BaseException as error:  # noqa: BLE001
                failures.append(error)
        coordinator.close()
        futures = [future for future in (first_future, second_future) if future]
        done, not_done = wait(futures, timeout=FUTURE_TIMEOUT_SECONDS)
        if not_done:
            failures.append(
                TimeoutError(f"{len(not_done)} direct-SQL worker(s) did not finish")
            )
        for future in done:
            try:
                future.result()
            except BaseException as error:  # noqa: BLE001
                failures.append(error)
        try:
            executor.shutdown(wait=True, cancel_futures=True)
        except BaseException as error:  # noqa: BLE001
            failures.append(error)

    if failures:
        if len(failures) == 1:
            raise failures[0]
        raise ExceptionGroup("Unique-slot concurrency failures", failures)

    state = database_state(database, account_id)
    history = [
        entry for entry in state["entries"] if entry.transaction_id == transaction_id
    ]
    assert [entry.entry_type for entry in history] == [
        "transaction",
        "reversal",
        "transaction",
    ]
    assert history[1].reverses_entry_id == history[0].id
    assert history[2].id == replacement_id
    assert state["transactions"][0].amount == Decimal("60.00")
    assert state["account"].balance == Decimal("940.00")
    assert state["active_slots"] == [(transaction_id, account_id, replacement_id)]
