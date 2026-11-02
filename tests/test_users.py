import pytest
from fastapi.testclient import TestClient
from personal_finance_api.main import app
from personal_finance_api.database import get_db
from personal_finance_api.models import User
from personal_finance_api.security import verify_password, verify_access_token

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


def test_successful_login(client):
    registration_response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201

    registered_user = registration_response.json()
    registered_user_id = registered_user["id"]

    login_response = client.post(
        "/users/login",
        json={
            "email": "test@example.com",
            "password": "password123"
        }
    )

    assert login_response.status_code == 200

    login_data = login_response.json()

    assert "access_token" in login_data
    assert login_data["token_type"] == "bearer"

    decoded_token = verify_access_token(login_data["access_token"])

    assert decoded_token is not None
    assert decoded_token["sub"] == str(registered_user_id)


def test_incorrect_password_login(client):
    registration_response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201

    login_response = client.post(
        "/users/login",
        json={
            "email": "test@example.com",
            "password": "wrongpassword"
        }
    )

    assert login_response.status_code == 401
    assert login_response.json()["detail"] == "Invalid email or password"


def test_nonexistent_user_login(client):
    login_response = client.post(
        "/users/login",
        json={
            "email": "nonexistent@example.com",
            "password": "password123"
        }
    )

    assert login_response.status_code == 401
    assert login_response.json()["detail"] == "Invalid email or password"


def test_authenticated_request(client):
    registration_response = client.post(
        "/users/register",
        json={
            "email": "test@example.com",
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201

    login_response = client.post(
        "/users/login",
        json={
            "email": "test@example.com",
            "password": "password123"
        }
    )

    assert login_response.status_code == 200
    access_token = login_response.json()["access_token"]

    authenticated_request_response = client.get(
        "/users/me",
        headers={"Authorization": f"Bearer {access_token}"}
    )

    assert authenticated_request_response.status_code == 200
    user_data = authenticated_request_response.json()
    assert user_data["email"] == "test@example.com"
    assert user_data["first_name"] == "Test"
    assert user_data["last_name"] == "User"
    assert "hashed_password" not in user_data
    assert "password" not in user_data


def test_missing_token_request(client):
    response = client.get(
        "/users/me"
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"


def test_invalid_token_request(client):
    response = client.get(
        "/users/me",
        headers={"Authorization": "Bearer invalid_token"}
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Could not validate credentials"
