import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from personal_finance_api.database import (
    get_runtime_engine,
    select_database_url,
    select_migration_database_url,
    validate_test_database_connection,
)


def test_development_runtime_uses_only_database_url():
    development_url = "postgresql+psycopg://user:pass@localhost:5433/finance"
    selected = select_database_url(
        "development",
        {"DATABASE_URL": development_url},
    )

    assert selected == development_url


def test_test_runtime_uses_only_test_database_url():
    test_url = "postgresql+psycopg://user:pass@localhost:5434/finance_test"
    assert (
        select_database_url(
            "test",
            {"TEST_DATABASE_NAME": "finance_test", "TEST_DATABASE_URL": test_url},
        )
        == test_url
    )


def test_development_runtime_requires_database_url():
    with pytest.raises(ValueError, match="DATABASE_URL is required"):
        select_database_url("development", {})


def test_test_runtime_requires_test_database_url():
    with pytest.raises(ValueError, match="TEST_DATABASE_URL is required"):
        select_database_url("test", {"TEST_DATABASE_NAME": "finance_test"})


def test_test_runtime_requires_explicit_database_name():
    with pytest.raises(ValueError, match="TEST_DATABASE_NAME is required"):
        select_database_url(
            "test",
            {"TEST_DATABASE_URL": "postgresql://app@localhost/finance_test"},
        )


def test_test_runtime_rejects_url_with_incorrect_database_name():
    with pytest.raises(ValueError, match="must target TEST_DATABASE_NAME"):
        select_database_url(
            "test",
            {
                "TEST_DATABASE_NAME": "finance_test",
                "TEST_DATABASE_URL": "postgresql://app@localhost/finance",
            },
        )


def test_migration_url_selection_does_not_require_runtime_credentials():
    development_migration_url = "postgresql://migrator:secret@localhost/finance"
    test_migration_url = "postgresql://migrator:secret@localhost/finance_test"

    assert (
        select_migration_database_url(
            "development", {"MIGRATION_DATABASE_URL": development_migration_url}
        )
        == development_migration_url
    )
    assert (
        select_migration_database_url(
            "test",
            {
                "TEST_DATABASE_NAME": "finance_test",
                "TEST_MIGRATION_DATABASE_URL": test_migration_url,
            },
        )
        == test_migration_url
    )


def test_test_migration_requires_explicit_database_identity():
    with pytest.raises(ValueError, match="TEST_DATABASE_NAME is required"):
        select_migration_database_url(
            "test",
            {
                "TEST_MIGRATION_DATABASE_URL": (
                    "postgresql://migrator@localhost/finance_test"
                )
            },
        )


def test_test_migration_rejects_url_with_incorrect_database_name():
    with pytest.raises(ValueError, match="must target TEST_DATABASE_NAME"):
        select_migration_database_url(
            "test",
            {
                "TEST_DATABASE_NAME": "finance_test",
                "TEST_MIGRATION_DATABASE_URL": (
                    "postgresql://migrator@localhost/finance"
                ),
            },
        )


def test_test_migration_rejects_configured_development_target_alias():
    with pytest.raises(ValueError, match="must not target the development"):
        select_migration_database_url(
            "test",
            {
                "TEST_DATABASE_NAME": "finance_test",
                "DATABASE_URL": "postgresql://app@localhost:5434/finance_test",
                "TEST_MIGRATION_DATABASE_URL": (
                    "postgresql://migrator@127.0.0.1:5434/finance_test"
                ),
            },
        )


def test_migration_only_process_imports_metadata_without_runtime_credentials():
    project_src = str(Path(__file__).parents[1] / "src")
    child_env = {
        key: value
        for key, value in os.environ.items()
        if not key.endswith("DATABASE_URL") and key != "APP_ENV"
    }
    child_env.update(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_NAME": "finance_test",
            "TEST_MIGRATION_DATABASE_URL": (
                "postgresql://migrator:secret@localhost/finance_test"
            ),
            "PYTHONPATH": project_src,
        }
    )

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import personal_finance_api.models; "
                "from personal_finance_api.database import ("
                "get_runtime_engine, get_app_env, select_migration_database_url); "
                "assert select_migration_database_url(get_app_env()) == "
                "'postgresql://migrator:secret@localhost/finance_test'; "
                "assert get_runtime_engine.cache_info().currsize == 0"
            ),
        ],
        cwd=Path(__file__).parents[1],
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_migrations_require_environment_specific_credentials():
    with pytest.raises(ValueError, match="MIGRATION_DATABASE_URL is required"):
        select_migration_database_url("development", {})
    with pytest.raises(ValueError, match="TEST_MIGRATION_DATABASE_URL is required"):
        select_migration_database_url("test", {})


def test_runtime_engine_is_lazy_and_needs_no_migration_credentials(monkeypatch):
    get_runtime_engine.cache_clear()
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://app:secret@localhost:5434/finance_test",
    )
    monkeypatch.setenv("TEST_DATABASE_NAME", "finance_test")
    monkeypatch.delenv("TEST_MIGRATION_DATABASE_URL", raising=False)

    engine = get_runtime_engine()
    try:
        assert engine.url == make_url(
            "postgresql+psycopg://app:secret@localhost:5434/finance_test"
        )
    finally:
        engine.dispose()
        get_runtime_engine.cache_clear()


def test_api_process_uses_runtime_url_without_loading_migration_dotenv(tmp_path):
    (tmp_path / ".env").write_text(
        "MIGRATION_DATABASE_URL=postgresql://migrator:secret@localhost/finance\n"
        "TEST_MIGRATION_DATABASE_URL=postgresql://migrator:secret@localhost/finance_test\n",
        encoding="utf-8",
    )
    project_src = str(Path(__file__).parents[1] / "src")
    child_env = {
        key: value
        for key, value in os.environ.items()
        if not key.endswith("DATABASE_URL") and key != "APP_ENV"
    }
    child_env.update(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_URL": (
                "postgresql+psycopg://app:secret@localhost:5434/finance_test"
            ),
            "TEST_DATABASE_NAME": "finance_test",
            "JWT_SECRET_KEY": "subprocess-test-secret",
            "PYTHONPATH": project_src,
        }
    )

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os; from personal_finance_api.database import get_runtime_engine; "
                "assert get_runtime_engine.cache_info().currsize == 0; "
                "import personal_finance_api.main; "
                "assert get_runtime_engine.cache_info().currsize == 0; "
                "assert 'MIGRATION_DATABASE_URL' not in os.environ; "
                "assert 'TEST_MIGRATION_DATABASE_URL' not in os.environ; "
                "engine = get_runtime_engine(); "
                "assert engine.url.database == 'finance_test'"
            ),
        ],
        cwd=tmp_path,
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_test_environment_rejects_development_database_even_with_host_alias():
    with pytest.raises(ValueError, match="different database"):
        select_database_url(
            "test",
            {
                "DATABASE_URL": "postgresql://user:dev@localhost:5432/finance",
                "TEST_DATABASE_NAME": "finance",
                "TEST_DATABASE_URL": "postgresql://user:test@127.0.0.1/finance",
            },
        )


def test_test_and_development_databases_may_share_server_but_not_database():
    assert select_database_url(
        "test",
        {
            "DATABASE_URL": "postgresql://user:pass@localhost:5432/finance",
            "TEST_DATABASE_NAME": "finance_test",
            "TEST_DATABASE_URL": "postgresql://user:pass@localhost:5432/finance_test",
        },
    ).endswith("/finance_test")


class _IdentityConnection:
    def __init__(self, identity):
        self.identity = identity
        self.active = False
        self.rollback_count = 0

    def in_transaction(self):
        return self.active

    def execute(self, _statement):
        self.active = True
        return self

    def one(self):
        return self.identity

    def rollback(self):
        self.active = False
        self.rollback_count += 1

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@pytest.mark.parametrize(
    ("identity", "message"),
    [
        (("other_db", "test", "10.0.0.3", 5432), "does not match"),
        (("finance_test", None, "10.0.0.3", 5432), "must have"),
        (("finance_test", "development", "10.0.0.3", 5432), "must have"),
    ],
)
def test_identity_validator_rejects_wrong_actual_name_or_marker(identity, message):
    connection = _IdentityConnection(identity)
    with pytest.raises(ValueError, match=message):
        validate_test_database_connection(
            connection,
            url="postgresql://app@localhost/finance_test",
            environ={"TEST_DATABASE_NAME": "finance_test"},
        )
    assert connection.rollback_count == 1
    assert not connection.active


class _IdentityEngine:
    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return self.connection

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def dispose(self):
        pass


def test_actual_identity_comparison_rejects_development_host_alias(monkeypatch):
    from personal_finance_api import database

    test_connection = _IdentityConnection(("finance_test", "test", "10.0.0.4", 5432))
    development_connection = _IdentityConnection(
        ("finance_test", "test", "10.0.0.4", 5432)
    )
    monkeypatch.setattr(
        database,
        "create_engine",
        lambda *_args, **_kwargs: _IdentityEngine(development_connection),
    )

    with pytest.raises(ValueError, match="resolves to the configured"):
        validate_test_database_connection(
            test_connection,
            url="postgresql://app@localhost:5434/finance_test",
            environ={
                "TEST_DATABASE_NAME": "finance_test",
                "DATABASE_URL": "postgresql://app@127.0.0.1:5434/finance_test",
            },
        )

    assert not test_connection.active
    assert not development_connection.active


def test_actual_postgresql_test_identity_when_dedicated_database_is_configured():
    test_url = os.environ.get("TEST_DATABASE_URL")
    test_name = os.environ.get("TEST_DATABASE_NAME")
    if not test_url or not test_name:
        pytest.skip("Dedicated PostgreSQL test identity is not configured")

    engine = create_engine(test_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            validate_test_database_connection(
                connection,
                url=test_url,
                environ={
                    "TEST_DATABASE_NAME": test_name,
                    "TEST_DATABASE_URL": test_url,
                },
            )
    finally:
        engine.dispose()


def test_actual_postgresql_host_alias_cannot_hide_development_target():
    test_url = os.environ.get("TEST_DATABASE_URL")
    test_name = os.environ.get("TEST_DATABASE_NAME")
    if not test_url or not test_name:
        pytest.skip("Dedicated PostgreSQL test identity is not configured")

    parsed = make_url(test_url)
    alternate_host = {"localhost": "127.0.0.1", "127.0.0.1": "localhost"}.get(
        parsed.host
    )
    if alternate_host is None:
        pytest.skip("Configured test host has no known local alias")

    development_alias = parsed.set(host=alternate_host)
    engine = create_engine(test_url, pool_pre_ping=True)
    try:
        with (
            engine.connect() as connection,
            pytest.raises(ValueError, match="resolves to the configured"),
        ):
            validate_test_database_connection(
                connection,
                url=test_url,
                environ={
                    "TEST_DATABASE_NAME": test_name,
                    "DATABASE_URL": development_alias.render_as_string(
                        hide_password=False
                    ),
                },
            )
    finally:
        engine.dispose()
