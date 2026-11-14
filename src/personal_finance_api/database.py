import os
from collections.abc import Mapping

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import declarative_base, sessionmaker

# Preserve explicitly supplied environment variables; use .env only as a fallback.
load_dotenv()


def _database_identity(url: str) -> tuple[str | None, int, str | None]:
    parsed = make_url(url)
    host = parsed.host.lower() if parsed.host else None
    if host in {"localhost", "127.0.0.1", "::1"}:
        host = "loopback"
    default_port = 5432 if parsed.drivername.startswith("postgresql") else -1
    return host, parsed.port or default_port, parsed.database


def select_database_url(app_env: str, environ: Mapping[str, str] = os.environ) -> str:
    """Select a URL for the requested environment, guarding test isolation."""
    if app_env == "development":
        database_url = environ.get("DATABASE_URL")
        if not database_url:
            raise ValueError("DATABASE_URL is required for development.")
        return database_url

    if app_env == "test":
        test_database_url = environ.get("TEST_DATABASE_URL")
        if not test_database_url:
            raise ValueError("TEST_DATABASE_URL is required for tests.")

        development_url = environ.get("DATABASE_URL")
        if (
            development_url
            and _database_identity(test_database_url)
            == _database_identity(development_url)
        ):
            raise ValueError(
                "TEST_DATABASE_URL must point to a different database than DATABASE_URL."
            )
        return test_database_url

    raise ValueError("APP_ENV must be either 'development' or 'test'.")


APP_ENV = os.getenv("APP_ENV", "development")
DATABASE_URL = select_database_url(APP_ENV)
connection_string = DATABASE_URL

engine = create_engine(DATABASE_URL, echo=False)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
