
from fastapi.testclient import TestClient


def test_create_account_authenticated(client):
    # Register a user
    registration_response = client.post(
        "/users/register",
        json={
            "email": "account_test@example.com",
            "password": "Password123!",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201
    user_id = registration_response.json()["id"]

    # Log in
    login_response = client.post(
        "/users/login",
        json={
            "email": "account_test@example.com",
            "password": "Password123!"
        }
    )

    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    # Create account
    response = client.post(
        "/accounts/",
        json={
            "account_name": "Test Account",
            "account_type": "checking",
            "balance": 1000.00,
            "currency": "USD"
        },
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 201

    data = response.json()

    assert data["account_name"] == "Test Account"
    assert data["account_type"] == "checking"
    assert float(data["balance"]) == 1000.00
    assert data["currency"] == "USD"
    assert data["user_id"] == user_id


def test_create_account_unauthenticated(client):
    response = client.post(
        "/accounts/",
        json={
            "account_name": "Test Account",
            "account_type": "checking",
            "balance": 1000.00,
            "currency": "USD"
        }
    )

    assert response.status_code == 401


def test_get_all_accounts_authenticated(client):
    # Register a user
    registration_response = client.post(
        "/users/register",
        json={
            "email": "get_all_accounts_test@example.com",
            "password": "Password123!",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201
    user_id = registration_response.json()["id"]

    # Log in
    login_response = client.post(
        "/users/login",
        json={
            "email": "get_all_accounts_test@example.com",
            "password": "Password123!"
        }
    )

    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    # Create an account
    create_response = client.post(
        "/accounts/",
        json={
            "account_name": "Test Account",
            "account_type": "checking",
            "balance": 1000.00,
            "currency": "USD"
        },
        headers={"Authorization": f"Bearer {token}"}
    )

    assert create_response.status_code == 201

    # Retrieve all accounts
    response = client.get(
        "/accounts/",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 1
    assert data[0]["account_name"] == "Test Account"
    assert data[0]["account_type"] == "checking"
    assert float(data[0]["balance"]) == 1000.00
    assert data[0]["currency"] == "USD"
    assert data[0]["user_id"] == user_id


def test_get_specific_account_authenticated(client):
    # Register a user
    registration_response = client.post(
        "/users/register",
        json={
            "email": "get_specific_account_test@example.com",
            "password": "Password123!",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201
    user_id = registration_response.json()["id"]

    # Log in
    login_response = client.post(
        "/users/login",
        json={
            "email": "get_specific_account_test@example.com",
            "password": "Password123!"
        }
    )

    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    # Create an account
    create_response = client.post(
        "/accounts/",
        json={
            "account_name": "Test Account",
            "account_type": "checking",
            "balance": 1000.00,
            "currency": "USD"
        },
        headers={"Authorization": f"Bearer {token}"}
    )

    assert create_response.status_code == 201
    account_id = create_response.json()["id"]

    # Retrieve the specific account
    response = client.get(
        f"/accounts/{account_id}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200

    data = response.json()

    assert data["account_name"] == "Test Account"
    assert data["account_type"] == "checking"
    assert float(data["balance"]) == 1000.00
    assert data["currency"] == "USD"
    assert data["user_id"] == user_id


def test_get_nonexistent_account_authenticated(client):
    # Register a user
    registration_response = client.post(
        "/users/register",
        json={
            "email": "nonexistent_account_test@example.com",
            "password": "Password123!",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201

    # Log in
    login_response = client.post(
        "/users/login",
        json={
            "email": "nonexistent_account_test@example.com",
            "password": "Password123!"
        }
    )

    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    # Attempt to retrieve a nonexistent account
    response = client.get(
        "/accounts/999999",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Account not found"


def test_user_cannot_retrieve_another_users_account(client):
    # Register User 1
    registration_response_1 = client.post(
        "/users/register",
        json={
            "email": "user1@example.com",
            "password": "Password123!",
            "first_name": "User",
            "last_name": "One"
        }
    )

    assert registration_response_1.status_code == 201

    # Register User 2
    registration_response_2 = client.post(
        "/users/register",
        json={
            "email": "user2@example.com",
            "password": "Password123!",
            "first_name": "User",
            "last_name": "Two"
        }
    )

    assert registration_response_2.status_code == 201

    # Log in as User 1
    login_response_1 = client.post(
        "/users/login",
        json={
            "email": "user1@example.com",
            "password": "Password123!"
        }
    )

    assert login_response_1.status_code == 200
    token_1 = login_response_1.json()["access_token"]

    # Create an account belonging to User 1
    create_response = client.post(
        "/accounts/",
        json={
            "account_name": "User 1 Savings",
            "account_type": "savings",
            "balance": 5000.00,
            "currency": "USD"
        },
        headers={"Authorization": f"Bearer {token_1}"}
    )

    assert create_response.status_code == 201
    account_id = create_response.json()["id"]

    # Log in as User 2
    login_response_2 = client.post(
        "/users/login",
        json={
            "email": "user2@example.com",
            "password": "Password123!"
        }
    )

    assert login_response_2.status_code == 200
    token_2 = login_response_2.json()["access_token"]

    # User 2 attempts to retrieve User 1's account
    response = client.get(
        f"/accounts/{account_id}",
        headers={"Authorization": f"Bearer {token_2}"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Account not found"


def test_get_accounts_when_user_has_no_accounts(client):
    # Register a user
    registration_response = client.post(
        "/users/register",
        json={
            "email": "empty_accounts@example.com",
            "password": "Password123!",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    assert registration_response.status_code == 201

    # Log in
    login_response = client.post(
        "/users/login",
        json={
            "email": "empty_accounts@example.com",
            "password": "Password123!"
        }
    )

    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    # Retrieve accounts
    response = client.get(
        "/accounts/",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    assert response.json() == []



def register_and_login(client, email="test@example.com"):
    """Register a user and return their access token."""
    client.post(
        "/users/register",
        json={
            "email": email,
            "password": "password123",
            "first_name": "Test",
            "last_name": "User"
        }
    )

    response = client.post(
        "/users/login",
        json={
            "email": email,
            "password": "password123"
        }
    )

    return response.json()["access_token"]


def create_account(client, token, account_name="Checking Account"):
    """Create an account and return its response data."""
    return client.post(
        "/accounts/",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "account_name": account_name,
            "account_type": "checking",
            "balance": "1000.00",
            "currency": "USD"
        }
    )


def test_update_one_account_field(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={"account_name": "Emergency Savings"}
    )

    assert response.status_code == 200
    data = response.json()

    assert data["account_name"] == "Emergency Savings"
    assert data["account_type"] == "checking"
    assert float(data["balance"]) == 1000.00
    assert data["currency"] == "USD"


def test_update_multiple_account_fields(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "account_name": "Updated Savings",
            "account_type": "savings",
            "balance": "2500.00"
        }
    )

    assert response.status_code == 200
    data = response.json()

    assert data["account_name"] == "Updated Savings"
    assert data["account_type"] == "savings"
    assert float(data["balance"]) == 2500.00
    assert data["currency"] == "USD"


def test_update_nonexistent_account(client):
    token = register_and_login(client)

    response = client.patch(
        "/accounts/999999",
        headers={"Authorization": f"Bearer {token}"},
        json={"account_name": "Updated Account"}
    )

    assert response.status_code == 404


def test_user_cannot_update_another_users_account(client):
    token1 = register_and_login(client, "user1@example.com")
    token2 = register_and_login(client, "user2@example.com")

    account = create_account(client, token1).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token2}"},
        json={"account_name": "Unauthorized Update"}
    )

    assert response.status_code == 404


def test_update_account_without_authentication(client):
    response = client.patch(
        "/accounts/1",
        json={"account_name": "Updated Account"}
    )

    assert response.status_code == 401


def test_update_account_with_empty_payload(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={}
    )

    assert response.status_code == 400


def test_update_account_with_null_value(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={"account_name": None}
    )

    assert response.status_code == 422


def test_update_account_with_negative_balance(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={"balance": "-100.00"}
    )

    assert response.status_code == 422


def test_update_account_with_invalid_account_type(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.patch(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={"account_type": "crypto"}
    )

    assert response.status_code == 422



def test_delete_account_authenticated(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    response = client.delete(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 204
    assert response.content == b""


def test_delete_nonexistent_account(client):
    token = register_and_login(client)

    response = client.delete(
        "/accounts/999999",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Account not found"


def test_user_cannot_delete_another_users_account(client):
    token1 = register_and_login(client, "user1@example.com")
    token2 = register_and_login(client, "user2@example.com")

    account = create_account(client, token1).json()

    response = client.delete(
        f"/accounts/{account['id']}",
        headers={"Authorization": f"Bearer {token2}"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Account not found"


def test_delete_account_without_authentication(client):
    response = client.delete("/accounts/1")

    assert response.status_code == 401


def test_deleted_account_no_longer_appears_in_account_list(client):
    token = register_and_login(client)
    account = create_account(client, token).json()

    headers = {"Authorization": f"Bearer {token}"}

    delete_response = client.delete(
        f"/accounts/{account['id']}",
        headers=headers
    )

    assert delete_response.status_code == 204

    get_response = client.get(
        "/accounts/",
        headers=headers
    )

    assert get_response.status_code == 200
    assert get_response.json() == []


