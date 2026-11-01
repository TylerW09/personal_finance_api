import pytest
from fastapi.testclient import TestClient
from personal_finance_api.main import app
from personal_finance_api.database import get_db
from personal_finance_api.models import User
from personal_finance_api.security import verify_password

@pytest.fixture
def client(session):
    def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db

    yield TestClient(app)

    app.dependency_overrides.clear()


def test_register_user(client):
    response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert response.status_code == 201

    data = response.json()

    assert data["id"] is not None
    assert data["email"] == "test@example.com"
    assert data["first_name"] == "Test"
    assert data["last_name"] == "User"

    assert "password" not in data
    assert "hashed_password" not in data


def test_password_hashed_before_stored(client, session):
    response = client.post(
        "/users/register",
        json={
            "email": "test2@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert response.status_code == 201

    # Retrieve the user from the test database
    db_user = session.query(User).filter(
        User.email == "test2@example.com"
    ).first()

    assert db_user is not None

    # Verify password was hashed
    assert db_user.hashed_password != "password123"
    assert verify_password("password123", db_user.hashed_password)

    # Verify sensitive information isn't returned
    data = response.json()
    assert "password" not in data
    assert "hashed_password" not in data


def test_register_duplicate_email(client):
    # First registration should succeed
    response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert response.status_code == 201

    # Second registration with the same email should fail
    duplicate_response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password456",
            "first_name": "Another",
            "last_name": "User"
        }
    )

    assert duplicate_response.status_code == 409
    assert duplicate_response.json()["detail"] == (
        "Email address is already registered"
    )