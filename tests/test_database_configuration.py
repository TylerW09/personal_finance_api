import os

import pytest
from dotenv import load_dotenv

from personal_finance_api.database import DATABASE_URL, select_database_url


def test_development_uses_database_url():
    development_url = "postgresql+psycopg://user:pass@localhost:5433/finance"
    selected = select_database_url(
        "development",
        {"DATABASE_URL": development_url, "TEST_DATABASE_URL": "unused"},
    )

    assert selected == development_url


def test_test_uses_test_database_url():
    test_url = "postgresql+psycopg://user:pass@localhost:5434/finance_test"
    selected = select_database_url(
        "test",
        {
            "DATABASE_URL": "postgresql+psycopg://user:pass@localhost:5433/finance",
            "TEST_DATABASE_URL": test_url,
        },
    )

    assert selected == test_url


def test_test_environment_requires_test_database_url():
    with pytest.raises(ValueError, match="TEST_DATABASE_URL is required"):
        select_database_url("test", {"DATABASE_URL": "postgresql://localhost/finance"})


def test_test_environment_rejects_development_database_even_with_host_alias():
    with pytest.raises(ValueError, match="different database"):
        select_database_url(
            "test",
            {
                "DATABASE_URL": "postgresql://user:dev@localhost:5432/finance",
                "TEST_DATABASE_URL": "postgresql://user:test@127.0.0.1/finance",
            },
        )


def test_test_and_development_databases_may_share_server_but_not_database():
    assert select_database_url(
        "test",
        {
            "DATABASE_URL": "postgresql://user:pass@localhost:5432/finance",
            "TEST_DATABASE_URL": "postgresql://user:pass@localhost:5432/finance_test",
        },
    ).endswith("/finance_test")


def test_explicit_environment_value_wins_over_dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://explicit-host/finance")
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql://dotenv-host/finance\n",
        encoding="utf-8",
    )

    load_dotenv(override=False)

    assert os.environ["DATABASE_URL"] == "postgresql://explicit-host/finance"


def test_application_engine_is_bound_to_test_url_in_pytest():
    assert os.environ["APP_ENV"] == "test"
    assert DATABASE_URL == os.environ["TEST_DATABASE_URL"]
