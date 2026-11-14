
# Personal Finance API - Development Instructions

## Project Overview
A personal finance management REST API built with Python and FastAPI.

## Technology Stack
- Python 3.13
- FastAPI
- PostgreSQL
- SQLAlchemy ORM
- Alembic
- Pydantic v2
- Docker Compose
- pytest
- uv

## Architecture
- Application code is located in src/personal_finance_api/
- API endpoints are organized in routes/
- Pydantic schemas are organized in schemas/
- SQLAlchemy models are in models.py
- Database configuration is in database.py
- Authentication logic is in security.py and dependencies.py
- Tests are located in tests/

## Development Rules
1. Follow the existing project architecture and coding conventions.
2. Avoid unnecessary dependencies.
3. Use SQLAlchemy ORM for database operations.
4. Use Pydantic for request and response validation.
5. Protect user-owned resources with ownership checks.
6. Never expose passwords, password hashes, JWT secrets, or sensitive data.
7. Use database transactions appropriately.
8. Add tests for new functionality and edge cases.
9. Do not modify existing migrations unless explicitly requested.
10. Avoid unrelated refactoring.

## Testing
- Run tests using: uv run pytest
- Run linting using: uv run ruff check .
- Use TEST_DATABASE_URL for automated tests.
- Never run destructive operations against the development database.

## Environment Safety
- Never print or expose .env contents.
- Never commit .env files or credentials.
- Do not delete database volumes or reset databases without explicit approval.

## Working Style
- Inspect relevant files before making changes.
- Explain the implementation plan before substantial changes.
- Make focused, incremental changes.
- Run relevant tests after implementation.
- Report modified files, test results, and any remaining concerns.
- Explain important technical decisions so the developer can understand the implementation.
