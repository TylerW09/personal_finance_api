from logging.config import fileConfig
from alembic import context
from personal_finance_api.database import Base
from sqlalchemy import create_engine
import personal_finance_api.models
import os
from dotenv import load_dotenv

load_dotenv(override=True)


# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option('sqlalchemy.url')
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()




def run_migrations_online() -> None:
    """Run migrations in online mode."""

    alembic_env = os.getenv("ALEMBIC_ENV")

    if alembic_env == "development":
        database_url = os.getenv("DATABASE_URL")
    elif alembic_env == "test":
        database_url = os.getenv("TEST_DATABASE_URL")
    else:
        raise ValueError(
            "ALEMBIC_ENV must be either 'development' or 'test'."
        )

    if not database_url:
        raise ValueError(
            f"Database URL is not configured for {alembic_env}."
        )

    connectable = create_engine(database_url)

    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata
            )

            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()



if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
