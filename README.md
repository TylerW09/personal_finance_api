# Personal Finance API

A secure, transaction-oriented personal finance backend built with **Python, FastAPI, and PostgreSQL**. The API provides authenticated financial account management, transaction tracking, and an append-only ledger architecture designed to preserve financial history and maintain balance integrity.

The project emphasizes backend engineering principles including database-level integrity constraints, transaction management, concurrency control, role-based database permissions, and automated PostgreSQL testing.

## Key Features

- **Authentication and authorization** — JWT-based authentication, Argon2 password hashing, and user-scoped resource access.
- **Account management** — Create, retrieve, update, and archive financial accounts.
- **Transaction management** — Record income and expenses, update transaction details, and void transactions without deleting financial history.
- **Append-only financial ledger** — Record financial changes as immutable ledger entries rather than directly modifying account balances.
- **Automatic balance maintenance** — PostgreSQL triggers maintain cached account balances when ledger entries are posted.
- **Balance reconciliation** — Compare cached account balances against ledger-derived balances to identify discrepancies.
- **Database-enforced integrity** — Constraints, triggers, foreign keys, and deferred checks protect financial consistency.
- **Concurrency control** — Explicit row locking and PostgreSQL concurrency tests protect financial operations from conflicting requests.
- **Database role separation** — Separate runtime, migration, and ledger-owner responsibilities.
- **Automated testing** — Unit, integration, migration, rollback, and PostgreSQL concurrency tests.

## Technology Stack

| Category | Technologies |
|---|---|
| Language | Python 3.13 |
| API Framework | FastAPI |
| Database | PostgreSQL 17 |
| ORM | SQLAlchemy |
| Database Migrations | Alembic |
| Data Validation | Pydantic v2 |
| Authentication | JWT, PyJWT |
| Password Security | Argon2, pwdlib |
| Containerization | Docker, Docker Compose |
| Dependency Management | uv |
| Testing | pytest, HTTPX |
| Code Quality | Ruff |

## Architecture

The application follows a layered backend architecture that separates HTTP request handling, business logic, database access, and financial ledger operations.

```text
                    Client
                      |
                      v
               FastAPI Application
                      |
          +-----------+-----------+
          |           |           |
          v           v           v
       Routes      Schemas    Dependencies
          |           |           |
          |      Validation       |
          |                       |
          +-----------+-----------+
                      |
                      v
                SQLAlchemy ORM
                      |
          +-----------+-----------+
          |                       |
          v                       v
    Application Services     PostgreSQL
          |                       |
          v                       |
     Ledger Service               |
          |                       |
          +-----------------------+
                      |
                      v
             Database Triggers
                      |
                      v
              Account Balances
```

### Application Layers

**Routes**
- Handle HTTP requests and responses.
- Enforce authenticated access and resource ownership.
- Coordinate database operations and transaction boundaries.
- Delegate ledger operations to the appropriate service.

**Schemas**
- Define request and response structures using Pydantic.
- Validate incoming data.
- Separate API representations from database models.

**Dependencies**
- Provide database sessions.
- Resolve the authenticated user.
- Apply reusable authentication and authorization logic.

**Models**
- Define SQLAlchemy database models and relationships.
- Represent users, accounts, transactions, and ledger entries.

**Services**
- Contain reusable business operations.
- Centralize ledger posting logic.
- Keep financial posting behavior separate from HTTP route implementations.

## Financial Data Architecture

### Append-Only Ledger

The central architectural decision is to treat the ledger as the source of truth for account balances.

Instead of directly changing an account's balance whenever a transaction occurs, the application records an immutable ledger entry representing the financial change.

For example:

| Operation | Ledger Entry |
|---|---:|
| Initial account balance | +$1,000.00 |
| Income transaction | +$500.00 |
| Expense transaction | -$150.00 |
| Balance adjustment | +$100.00 |
| **Final balance** | **$1,450.00** |

The account's displayed balance is maintained as a cached projection of its ledger entries.

Conceptually:

`Account Balance = SUM(Account Ledger Entries)`

PostgreSQL triggers update the cached account balance whenever a ledger entry is inserted.

### Ledger Entry Types

| Entry Type | Purpose |
|---|---|
| `opening_balance` | Establishes an account's initial balance |
| `migration_adjustment` | Preserves historical balances during ledger migration |
| `transaction` | Records income or expense activity |
| `balance_adjustment` | Records manual balance corrections |
| `reversal` | Reverses a previous ledger entry |

### Why an Append-Only Ledger?

Traditional CRUD implementations often update or delete financial records directly. This can make historical changes difficult to reconstruct and can introduce inconsistencies between transaction history and account balances.

This project uses an append-only approach instead:

- Ledger entries cannot be updated or deleted through normal database operations.
- Transaction corrections create reversal entries and replacement entries.
- Voided transactions retain their historical records.
- Account balance changes are represented through ledger adjustments.
- Account balances can be independently reconciled against ledger history.

This design preserves an auditable record of financial activity.

### Transaction Atomicity

Financial operations must not leave partially updated records.

For example, creating an expense involves:

1. Validating the authenticated user's ownership of the account.
2. Creating the transaction record.
3. Posting the corresponding ledger entry.
4. Updating the cached account balance through a database trigger.
5. Committing the operation.

These changes occur within a database transaction. If an operation fails, the transaction is rolled back.

The same principle applies to financial transaction updates and voiding.

### Transaction Updates and Reversals

Financial changes are not silently overwritten in the ledger.

When an existing transaction's amount or type changes:

1. The original ledger posting is reversed.
2. A replacement posting is created.
3. The transaction record is updated.
4. All changes are committed atomically.

When a transaction is deleted through the API, it is soft-voided rather than physically deleted. Its original financial posting and reversal remain in the ledger.

Metadata-only changes do not create unnecessary financial ledger entries.

### Account Archival

Accounts are archived using an `archived_at` timestamp instead of being physically deleted.

Archived accounts:
- Are excluded from normal account listings.
- Cannot receive new transactions.
- Cannot be modified through normal account operations.
- Retain their transaction and ledger history.
- Remain available to historical reconciliation operations.

This preserves financial history while preventing further activity on archived accounts.

## Database Integrity and Concurrency

Financial consistency is enforced at multiple levels rather than relying exclusively on application code.

### PostgreSQL Integrity Controls

The database uses:

- Foreign key constraints to preserve relationships.
- Check constraints to validate ledger entry types and amounts.
- Unique constraints and partial indexes to prevent duplicate financial postings.
- Triggers to maintain account balances.
- Append-only protections against ledger modification and deletion.
- Deferred constraint checks to validate transaction and ledger consistency at commit time.
- Restrictions against direct account balance modification.

These controls provide an additional layer of protection if an application operation attempts to violate financial invariants.

### Concurrency Control

Concurrent financial operations can otherwise produce stale reads, conflicting updates, or inconsistent balances.

The API uses PostgreSQL row-level locking to coordinate sensitive operations.

Transaction mutation operations follow an explicit lock order:

`Active Posting Slot → Account Row → Transaction Row`

An active-posting slot provides a database-level mechanism for ensuring that a transaction does not have multiple active financial postings.

The API is the supported interface for transaction mutations. Arbitrary direct SQL transaction mutations are not supported because they may acquire locks in a different order and cause deadlocks.

### Database Role Separation

The database architecture separates responsibilities across PostgreSQL roles:

| Role | Responsibility |
|---|---|
| Bootstrap administrator | Initial database provisioning and exceptional administration |
| `personal_finance_migrator` | Executes schema migrations |
| `personal_finance_app` | Performs application runtime operations |
| `personal_finance_ledger_owner` | Owns privileged ledger functions |

The runtime application role does not receive unrestricted database ownership or permission to directly modify cached account balances.

This limits the privileges available to the API during normal operation.

## API Overview

The API exposes authenticated endpoints for user management, account management, transaction management, and financial reconciliation.

| Resource | Capabilities |
|---|---|
| Authentication | User registration and login |
| Users | Retrieve the authenticated user's profile |
| Accounts | Create, retrieve, update, archive, and reconcile accounts |
| Transactions | Create, retrieve, update, and void financial transactions |

Interactive API documentation is available through FastAPI's Swagger UI at `/docs` and ReDoc at `/redoc`.

## Project Structure

```text
personal_finance_api/
│
├── alembic/
│   ├── versions/
│   ├── env.py
│   └── ...
│
├── scripts/
│   └── provision_database_roles.sh
│
├── src/
│   └── personal_finance_api/
│       ├── main.py
│       ├── database.py
│       ├── models.py
│       ├── security.py
│       ├── dependencies.py
│       │
│       ├── schemas/
│       ├── routes/
│       │
│       └── services/
│           └── ledger.py
│
├── tests/
│   ├── conftest.py
│   ├── test_accounts.py
│   ├── test_transactions.py
│   ├── test_models.py
│   ├── test_account_ledger_model.py
│   ├── test_account_ledger_migration.py
│   ├── test_database_configuration.py
│   └── test_postgres_concurrency.py
│
├── compose.yaml
├── alembic.ini
├── pyproject.toml
├── uv.lock
├── .env.example
├── .gitignore
└── README.md
```

## Getting Started

### Prerequisites

- Python 3.13+
- Docker Desktop
- Docker Compose
- uv

### 1. Clone the Repository

```bash
git clone https://github.com/TylerW09/personal_finance_api.git

cd personal_finance_api
```

### 2. Install Dependencies

```bash
uv sync --dev
```

### 3. Configure Environment Variables

Create your local environment configuration using the provided example:

```bash
cp .env.example .env
```

Configure the required credentials and database settings.

Important configuration considerations:

- Use separate runtime and migration database credentials.
- Keep development and test database URLs separate.
- Set `TEST_DATABASE_NAME=personal_finance_test`.
- Configure `POSTGRES_APP_PASSWORD` and `POSTGRES_MIGRATOR_PASSWORD`.
- Configure a strong JWT signing key.
- Never commit `.env` or database credentials to version control.

The application and Alembic use separate database configuration paths. The API process requires runtime credentials, while migration commands require migration credentials.

### 4. Start PostgreSQL

Start the development database:

```bash
docker compose up -d db
```

Start the dedicated test database:

```bash
docker compose --profile test up -d db-test
```

Start both databases:

```bash
docker compose --profile test up -d
```

The development and test databases use separate containers and persistent volumes.

### 5. Provision Database Roles

The project includes a provisioning script:

`scripts/provision_database_roles.sh`

It configures the application, migration, and ledger-owner roles and assigns the appropriate database permissions.

Provisioning requires an explicit environment designation:

- `development` for the development database.
- `test` for the dedicated test database.

The script also configures and verifies the database-level environment marker.

For an existing persistent database, follow the provisioning instructions and verify its actual database name before making changes. Compose environment variables do not rename databases stored in existing volumes.

### 6. Apply Database Migrations

Upgrade the selected database to the latest Alembic revision:

```bash
uv run alembic upgrade head
```

Ensure the migration process receives the correct migration database URL and environment configuration before executing the command.

Useful Alembic commands:

```bash
# Display the current database revision
uv run alembic current

# Display migration history
uv run alembic history

# Display the latest migration revision
uv run alembic heads

# Upgrade to the latest revision
uv run alembic upgrade head
```

### 7. Run the API

Start the development server:

```bash
uv run uvicorn personal_finance_api.main:app --reload
```

Interactive API documentation:

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`

## Testing

The project uses pytest for automated testing, including PostgreSQL-specific integration and concurrency tests.

Run the complete test suite:

```bash
uv run pytest
```

Run a specific test module:

```bash
uv run pytest tests/test_transactions.py
```

Run database configuration tests:

```bash
uv run pytest tests/test_database_configuration.py
```

Run PostgreSQL concurrency tests:

```bash
uv run pytest tests/test_postgres_concurrency.py
```

Run tests with additional skip information:

```bash
uv run pytest -q -rs
```

**Important:** Test execution requires explicit test database configuration. The application validates the actual PostgreSQL database name and its database-level environment marker before allowing test operations.

Never point the test suite at the development database.

### Code Quality

Run Ruff:

```bash
uv run ruff check .
```

Check formatting:

```bash
uv run ruff format --check .
```

Apply formatting:

```bash
uv run ruff format .
```

Check whitespace errors in Git changes:

```bash
git diff --check
```

## Important Engineering Decisions

| Decision | Rationale |
|---|---|
| Append-only ledger | Preserves financial history and provides an auditable record of balance changes |
| Cached account balance | Provides efficient balance reads without repeatedly aggregating the entire ledger |
| PostgreSQL triggers | Keeps cached balance updates close to the source of truth |
| Atomic database transactions | Prevents partially completed financial operations |
| Reversal-based corrections | Preserves original financial activity instead of overwriting history |
| Soft deletion and archival | Retains historical financial records |
| Deferred database constraints | Validates related transaction and ledger state at commit time |
| Explicit row locking | Coordinates concurrent financial operations |
| Active-posting slots | Prevents multiple active ledger postings for a transaction |
| Role-based database permissions | Limits the privileges available to the runtime application |
| Separate runtime and migration credentials | Reduces the privileges and secrets exposed to the API process |
| Test database identity validation | Prevents tests and migrations from accidentally targeting development data |

## Future Improvements

Potential areas for continued development include:

- CI/CD automation for linting, testing, and migration validation.
- API rate limiting and additional authentication protections.
- Structured application logging and observability.
- API pagination, filtering, and sorting improvements.
- Integration and deployment documentation.
- Additional financial reporting and analytics endpoints.
- Production deployment with managed PostgreSQL and secret management.

## Engineering Focus

This project was designed to go beyond basic CRUD functionality.

Its primary engineering challenges involve maintaining financial consistency, preserving historical data, controlling database permissions, and handling concurrent operations safely.

The architecture emphasizes PostgreSQL-enforced invariants and explicit transaction boundaries so that financial correctness is not dependent solely on individual API routes.

---

**Author:** Tyler Williams
