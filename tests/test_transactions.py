
# Test authenticated user successfully creates a transaction.
def test_create_transaction_success(client, authenticated_user, test_account):
    response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {authenticated_user['token']}"}
    )

    assert response.status_code == 201

    data = response.json()
    assert data["account_id"] == test_account["id"]
    assert data["amount"] == "100.00"
    assert data["transaction_type"] == "expense"
    assert data["description"] == "Test transaction"
    assert data["category"] == "groceries"
    assert data["transaction_date"] == "2026-11-07"
    assert "id" in data
    assert "created_at" in data


# Test unauthenticated user cannot create a transaction.
def test_create_transaction_unauthenticated(client, test_account):
    response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        }
    )

    assert response.status_code == 401


# Test user cannot create a transaction under another user's account.
def test_create_transaction_another_user_account(
    client, authenticated_user, other_user_account
):
    response = client.post(
        "/transactions/",
        json={
            "account_id": other_user_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {authenticated_user['token']}"}
    )

    assert response.status_code == 404


# Test user cannot create a transaction with a nonexistent account.
def test_create_transaction_nonexistent_account(client, authenticated_user):
    response = client.post(
        "/transactions/",
        json={
            "account_id": 999999,
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {authenticated_user['token']}"}
    )

    assert response.status_code == 404


# Test user cannot create a transaction with a negative amount.
def test_create_transaction_negative_amount(
    client, authenticated_user, test_account
):
    response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": -100.00,
            "transaction_type": "expense",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {authenticated_user['token']}"}
    )

    assert response.status_code == 422


# Test user cannot create a transaction with a zero amount.
def test_create_transaction_zero_amount(
    client, authenticated_user, test_account
):
    response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 0,
            "transaction_type": "expense",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {authenticated_user['token']}"}
    )

    assert response.status_code == 422


# Test user cannot create a transaction with an invalid transaction type.
def test_create_transaction_invalid_type(
    client, authenticated_user, test_account
):
    response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "invalid_type",
            "description": "Test transaction",
            "category": "groceries",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {authenticated_user['token']}"}
    )

    assert response.status_code == 422
