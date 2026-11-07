import os

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from personal_finance_api.database import get_db
from personal_finance_api.main import app

load_dotenv()

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

if not TEST_DATABASE_URL:
    raise ValueError("TEST_DATABASE_URL is not configured")

engine = create_engine(TEST_DATABASE_URL)

TestingSessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)


@pytest.fixture
def session():
    connection = engine.connect()
    transaction = connection.begin()

    db = TestingSessionLocal(bind=connection)

    try:
        yield db
    finally:
        db.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def client(session):
    def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db

    yield TestClient(app)

    app.dependency_overrides.clear()


@pytest.fixture
def authenticated_user(client):
    # Register user
    register_response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert register_response.status_code == 201

    # Login user
    login_response = client.post(
        "/users/login",
        json={
            "email": "test@example.com",
            "password": "password123"
        }
    )

    assert login_response.status_code == 200

    return {
        "token": login_response.json()["access_token"]
    }


@pytest.fixture
def test_account(client, authenticated_user):
    response = client.post(
        "/accounts/",
        json={
            "account_name": "Checking Account",
            "account_type": "checking",
            "balance": "1000.00",
            "currency": "USD"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 201

    return response.json()


@pytest.fixture
def other_user_account(client):
    # Register another user
    register_response = client.post(
        "/users/register",
        json={
            "email": "other@example.com",
            "password": "password123",
            "first_name": "Other",
            "last_name": "User"
        }
    )

    assert register_response.status_code == 201

    # Login the second user
    login_response = client.post(
        "/users/login",
        json={
            "email": "other@example.com",
            "password": "password123"
        }
    )

    assert login_response.status_code == 200

    token = login_response.json()["access_token"]

    # Create an account belonging to the second user
    account_response = client.post(
        "/accounts/",
        json={
            "account_name": "Other User Account",
            "account_type": "checking",
            "balance": "500.00",
            "currency": "USD"
        },
        headers={
            "Authorization": f"Bearer {token}"
        }
    )

    assert account_response.status_code == 201

    return account_response.json()
