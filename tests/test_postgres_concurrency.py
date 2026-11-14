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
from sqlalchemy.orm import sessionmaker

from alembic import command
from personal_finance_api import database as database_config
from personal_finance_api.database import get_db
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
TEST_DATABASE_NAME = os.getenv("POSTGRES_TEST_DB") or "personal_finance_test"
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
    if not url.drivername.startswith("postgresql"):
        raise RuntimeError("Concurrency tests require PostgreSQL")
    if url.host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Concurrency tests require the local Compose test service")
    if url.database != TEST_DATABASE_NAME:
        raise RuntimeError(
            "TEST_DATABASE_URL does not name the configured test database"
        )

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
    original_database_url = database_config.DATABASE_URL
    original_pgoptions = os.environ.get("PGOPTIONS")
    original_app_env = os.environ.get("APP_ENV")
    original_test_url = os.environ.get("TEST_DATABASE_URL")
    observed_schemas: list[str] = []

    def record_migration_connection_schema(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SELECT current_schema()")
            observed_schemas.append(cursor.fetchone()[0])
        finally:
            cursor.close()

    event.listen(Engine, "connect", record_migration_connection_schema)
    database_config.DATABASE_URL = target_url.render_as_string(hide_password=False)
    os.environ["APP_ENV"] = "test"
    os.environ["TEST_DATABASE_URL"] = target_url.render_as_string(hide_password=False)
    # Exclude public while Alembic runs. If public is on the search path,
    # Alembic may discover and reuse its existing alembic_version table.
    os.environ["PGOPTIONS"] = f"-csearch_path={schema_name}"

    try:
        config = Config(str(ROOT / "alembic.ini"))
        command.upgrade(config, "head")
    finally:
        event.remove(Engine, "connect", record_migration_connection_schema)
        database_config.DATABASE_URL = original_database_url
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

    return tuple(observed_schemas)


@dataclass
class ConcurrencyDatabase:
    engine: Engine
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
    admin_engine = create_engine(
        test_url,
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
            before_public = _public_catalog_snapshot(connection)
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema_name}"')
            connection.commit()
            schema_created = True

        migration_schemas = _upgrade_schema_with_alembic(schema_name, test_url)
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
            current_schema = connection.execute(
                text("SELECT current_schema()")
            ).scalar_one()
            assert current_schema == schema_name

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
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert version == "c84f31a7d209"

            required_tables = {
                "users",
                "accounts",
                "transactions",
                "account_ledger_entries",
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
        if connection.info.get(
            "concurrency_worker"
        ) == self.waiter and is_account_for_update(statement):
            self.waiter_attempting.set()

    def after_cursor_execute(
        self, connection, _cursor, statement, _parameters, _context, _many
    ):
        if connection.info.get(
            "concurrency_worker"
        ) != self.holder or not is_account_for_update(statement):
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
        with database.engine.connect() as connection:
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
        return {
            "account": account,
            "entries": entries,
            "transactions": transactions,
            "ledger_total": ledger_total,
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
