import os
from collections.abc import Mapping
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import declarative_base, sessionmaker


def _database_identity(url: str) -> tuple[str | None, int, str | None]:
    parsed = make_url(url)
    host = parsed.host.lower() if parsed.host else None
    if host in {"localhost", "127.0.0.1", "::1"}:
        host = "loopback"
    default_port = 5432 if parsed.drivername.startswith("postgresql") else -1
    return host, parsed.port or default_port, parsed.database


def get_app_env(environ: Mapping[str, str] = os.environ) -> str:
    app_env = environ.get("APP_ENV", "development")
    if app_env not in {"development", "test"}:
        raise ValueError("APP_ENV must be either 'development' or 'test'.")
    return app_env


def _test_database_name(environ: Mapping[str, str]) -> str:
    expected_name = environ.get("TEST_DATABASE_NAME", "").strip()
    if not expected_name:
        raise ValueError("TEST_DATABASE_NAME is required in test mode.")
    return expected_name


def _validate_test_database_url(url: str, environ: Mapping[str, str]) -> None:
    expected_name = _test_database_name(environ)
    parsed = make_url(url)
    if not parsed.drivername.startswith("postgresql"):
        raise ValueError("Test database URLs must use PostgreSQL.")
    if parsed.database != expected_name:
        raise ValueError(
            f"Test database URL must target TEST_DATABASE_NAME ({expected_name})."
        )


def select_database_url(app_env: str, environ: Mapping[str, str] = os.environ) -> str:
    """Select a runtime URL and fail closed for test database configuration."""
    if app_env == "development":
        database_url = environ.get("DATABASE_URL")
        if not database_url:
            raise ValueError("DATABASE_URL is required for development.")
        return database_url

    if app_env == "test":
        test_database_url = environ.get("TEST_DATABASE_URL")
        if not test_database_url:
            raise ValueError("TEST_DATABASE_URL is required for tests.")

        _validate_test_database_url(test_database_url, environ)
        development_url = environ.get("DATABASE_URL")
        if development_url and _database_identity(
            test_database_url
        ) == _database_identity(development_url):
            raise ValueError(
                "TEST_DATABASE_URL must point to a different database than DATABASE_URL."
            )
        return test_database_url

    raise ValueError("APP_ENV must be either 'development' or 'test'.")


def select_migration_database_url(
    app_env: str, environ: Mapping[str, str] = os.environ
) -> str:
    """Select Alembic's URL independently from runtime configuration."""
    variable = {
        "development": "MIGRATION_DATABASE_URL",
        "test": "TEST_MIGRATION_DATABASE_URL",
    }.get(app_env)
    if variable is None:
        raise ValueError("APP_ENV must be either 'development' or 'test'.")

    migration_url = environ.get(variable)
    if not migration_url:
        raise ValueError(f"{variable} is required for Alembic migrations.")

    if app_env == "test":
        _validate_test_database_url(migration_url, environ)
        development_url = environ.get("DATABASE_URL")
        if development_url and _database_identity(migration_url) == _database_identity(
            development_url
        ):
            raise ValueError(
                "TEST_MIGRATION_DATABASE_URL must not target the development database."
            )
    return migration_url


def _postgres_identity(
    connection,
) -> tuple[str, str | None, str | None, int | None]:
    row = connection.execute(
        text(
            """
            SELECT current_database(),
                   (
                       SELECT split_part(database_setting.setting, '=', 2)
                       FROM pg_db_role_setting AS role_settings
                       JOIN pg_database AS databases
                         ON databases.oid = role_settings.setdatabase
                       CROSS JOIN LATERAL unnest(role_settings.setconfig)
                           AS database_setting(setting)
                       WHERE role_settings.setrole = 0
                         AND databases.datname = current_database()
                         AND split_part(database_setting.setting, '=', 1)
                             = 'personal_finance.environment'
                       LIMIT 1
                   ),
                   inet_server_addr()::text,
                   inet_server_port()
            """
        )
    ).one()
    return row[0], row[1], row[2], row[3]


def validate_test_database_connection(
    connection,
    *,
    url: str,
    environ: Mapping[str, str] = os.environ,
) -> None:
    """Validate actual PostgreSQL identity before test work begins.

    If DATABASE_URL is configured, its actual server identity is checked using
    read-only queries so host aliases cannot bypass URL-level comparisons.
    """
    _validate_test_database_url(url, environ)
    expected_name = _test_database_name(environ)
    transaction_was_active = connection.in_transaction()
    try:
        actual_name, marker, server_address, server_port = _postgres_identity(
            connection
        )
        if actual_name != expected_name:
            raise ValueError(
                "Connected PostgreSQL database does not match TEST_DATABASE_NAME."
            )
        if marker != "test":
            raise ValueError(
                "Test database must have personal_finance.environment set to 'test'."
            )

        development_url = environ.get("DATABASE_URL")
        if development_url:
            development_engine = create_engine(
                development_url,
                pool_pre_ping=True,
                connect_args={"connect_timeout": 5},
            )
            try:
                with development_engine.connect() as development_connection:
                    (
                        development_name,
                        _development_marker,
                        development_address,
                        development_port,
                    ) = _postgres_identity(development_connection)
                    development_connection.rollback()
            except Exception as error:
                raise ValueError(
                    "Cannot verify the test database is separate from DATABASE_URL."
                ) from error
            finally:
                development_engine.dispose()

            if (
                actual_name == development_name
                and server_address == development_address
                and server_port == development_port
            ):
                raise ValueError(
                    "Test connection resolves to the configured development database."
                )
    finally:
        if not transaction_was_active and connection.in_transaction():
            connection.rollback()


@lru_cache(maxsize=1)
def get_runtime_engine():
    """Create the runtime engine on first use, never on module import."""
    database_url = select_database_url(get_app_env())
    return create_engine(database_url, echo=False)


@lru_cache(maxsize=1)
def _get_runtime_session_factory():
    return sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=get_runtime_engine(),
    )


Base = declarative_base()


def get_db():
    engine = get_runtime_engine()
    connection = engine.connect()
    if get_app_env() == "test":
        try:
            validate_test_database_connection(
                connection,
                url=select_database_url("test"),
            )
            connection.rollback()
        except Exception:
            connection.close()
            raise

    db = _get_runtime_session_factory()(bind=connection)
    try:
        yield db
    finally:
        db.close()
        connection.close()
