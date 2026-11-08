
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


def test_get_transactions_success(client, authenticated_user, test_account):
    # Create two transactions
    for amount, transaction_type, description in [
        (100.00, "expense", "Groceries"),
        (500.00, "income", "Salary")
    ]:
        client.post(
            "/transactions/",
            json={
                "account_id": test_account["id"],
                "amount": amount,
                "transaction_type": transaction_type,
                "description": description,
                "category": "general",
                "transaction_date": "2026-11-07"
            },
            headers={
                "Authorization": f"Bearer {authenticated_user['token']}"
            }
        )

    response = client.get(
        "/transactions/",
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 200

    data = response.json()
    assert len(data) == 2
    assert data[0]["description"] == "Groceries"
    assert data[1]["description"] == "Salary"


def test_get_transactions_empty(client, authenticated_user):
    response = client.get(
        "/transactions/",
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 200
    assert response.json() == []


def test_get_transactions_unauthenticated(client):
    response = client.get("/transactions/")

    assert response.status_code == 401


def test_get_transactions_user_isolation(
    client, authenticated_user, test_account, other_user_account
):
    # Create a transaction belonging to the authenticated user
    client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "My transaction",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    # Register and authenticate the other user
    other_user_response = client.post(
        "/users/login",
        json={
            "email": "other@example.com",
            "password": "password123"
        }
    )
    assert other_user_response.status_code == 200

    other_token = other_user_response.json()["access_token"]

    # Create a transaction belonging to the other user
    client.post(
        "/transactions/",
        json={
            "account_id": other_user_account["id"],
            "amount": 200.00,
            "transaction_type": "expense",
            "description": "Other user's transaction",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {other_token}"
        }
    )

    # Retrieve transactions as the authenticated user
    response = client.get(
        "/transactions/",
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 200

    data = response.json()
    assert len(data) == 1
    assert data[0]["description"] == "My transaction"


def test_get_transaction_success(client, authenticated_user, test_account):
    # Create a transaction
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    # Retrieve the transaction
    response = client.get(
        f"/transactions/{transaction_id}",
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 200

    data = response.json()
    assert data["id"] == transaction_id
    assert data["account_id"] == test_account["id"]
    assert data["amount"] == "100.00"
    assert data["transaction_type"] == "expense"
    assert data["description"] == "Groceries"
    assert data["category"] == "general"


def test_get_transaction_not_found(client, authenticated_user):
    response = client.get(
        "/transactions/999999",
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Transaction not found"


def test_get_transaction_another_user(
    client, authenticated_user, other_user_account
):
    # Authenticate the other user
    login_response = client.post(
        "/users/login",
        json={
            "email": "other@example.com",
            "password": "password123"
        }
    )

    other_token = login_response.json()["access_token"]

    # Create a transaction belonging to the other user
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": other_user_account["id"],
            "amount": 200.00,
            "transaction_type": "expense",
            "description": "Other user's transaction",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {other_token}"
        }
    )

    transaction_id = create_response.json()["id"]

    # Attempt to retrieve it as the first user
    response = client.get(
        f"/transactions/{transaction_id}",
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Transaction not found"


def test_get_transaction_unauthenticated(client):
    response = client.get("/transactions/1")

    assert response.status_code == 401


def test_update_transaction_amount(client, authenticated_user, test_account):
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"amount": 150.00},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 200
    assert response.json()["amount"] == "150.00"
    assert response.json()["description"] == "Groceries"


def test_update_transaction_multiple_fields(
    client, authenticated_user, test_account
):
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={
            "amount": 200.00,
            "description": "Monthly groceries",
            "category": "food"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 200

    data = response.json()
    assert data["amount"] == "200.00"
    assert data["description"] == "Monthly groceries"
    assert data["category"] == "food"
    assert data["transaction_type"] == "expense"


def test_update_transaction_not_found(client, authenticated_user):
    response = client.patch(
        "/transactions/999999",
        json={"amount": 150.00},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Transaction not found"


def test_update_transaction_another_user(
    client, authenticated_user, other_user_account
):
    login_response = client.post(
        "/users/login",
        json={
            "email": "other@example.com",
            "password": "password123"
        }
    )

    other_token = login_response.json()["access_token"]

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": other_user_account["id"],
            "amount": 200.00,
            "transaction_type": "expense",
            "description": "Other user's transaction",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {other_token}"}
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"amount": 500.00},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Transaction not found"


def test_update_transaction_unauthenticated(client):
    response = client.patch(
        "/transactions/1",
        json={"amount": 150.00}
    )

    assert response.status_code == 401


def test_update_transaction_empty_body(
    client, authenticated_user, test_account
):
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "No fields to update"


def test_update_transaction_null_value(
    client, authenticated_user, test_account
):
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"category": None},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Field 'category' cannot be None"


def test_update_transaction_negative_amount(
    client, authenticated_user, test_account
):
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"amount": -50.00},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 422


def test_update_transaction_invalid_type(
    client, authenticated_user, test_account
):
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": 100.00,
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "general",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"transaction_type": "invalid_type"},
        headers={
            "Authorization": f"Bearer {authenticated_user['token']}"
        }
    )

    assert response.status_code == 422


def test_delete_transaction(client, authenticated_user, test_account):
    token = authenticated_user["token"]

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": test_account["id"],
            "amount": "75.50",
            "transaction_type": "expense",
            "description": "Dinner",
            "category": "Food",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {token}"}
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.delete(
        f"/transactions/{transaction_id}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 204
    assert response.content == b""

    # Verify the transaction was actually deleted
    get_response = client.get(
        f"/transactions/{transaction_id}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert get_response.status_code == 404


def test_delete_transaction_not_found(client, authenticated_user):
    token = authenticated_user["token"]

    response = client.delete(
        "/transactions/999999",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Transaction not found"


def test_delete_transaction_another_user(
    client,
    authenticated_user,
    other_user_account
):
    token = authenticated_user["token"]

    # Log in as the other user
    login_response = client.post(
        "/users/login",
        json={
            "email": "other@example.com",
            "password": "password123"
        }
    )

    assert login_response.status_code == 200
    other_user_token = login_response.json()["access_token"]

    # Create a transaction owned by the other user
    create_response = client.post(
        "/transactions/",
        json={
            "account_id": other_user_account["id"],
            "amount": "100.00",
            "transaction_type": "expense",
            "description": "Other user's purchase",
            "category": "Shopping",
            "transaction_date": "2026-11-07"
        },
        headers={
            "Authorization": f"Bearer {other_user_token}"
        }
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    # Attempt to delete it as the authenticated first user
    response = client.delete(
        f"/transactions/{transaction_id}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Transaction not found"


def test_delete_transaction_unauthenticated(client):
    response = client.delete("/transactions/1")

    assert response.status_code == 401


def test_create_income_updates_account_balance(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]

    response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "250.00",
            "transaction_type": "income",
            "description": "Salary",
            "category": "Income",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 201

    account_response = client.get(
        f"/accounts/{account_id}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert account_response.status_code == 200
    assert account_response.json()["balance"] == "1250.00"


def test_create_expense_updates_account_balance(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]

    response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "150.00",
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "Food",
            "transaction_date": "2026-11-07"
        },
        headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 201

    account_response = client.get(
        f"/accounts/{account_id}",
        headers={"Authorization": f"Bearer {token}"}
    )

    assert account_response.status_code == 200
    assert account_response.json()["balance"] == "850.00"


def test_update_transaction_amount_updates_balance(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]
    headers = {"Authorization": f"Bearer {token}"}

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "100.00",
            "transaction_type": "expense",
            "description": "Groceries",
            "category": "Food",
            "transaction_date": "2026-11-07"
        },
        headers=headers
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"amount": "150.00"},
        headers=headers
    )

    assert response.status_code == 200

    account_response = client.get(
        f"/accounts/{account_id}",
        headers=headers
    )

    assert account_response.json()["balance"] == "850.00"


def test_update_transaction_type_expense_to_income(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]
    headers = {"Authorization": f"Bearer {token}"}

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "100.00",
            "transaction_type": "expense",
            "description": "Purchase",
            "category": "Shopping",
            "transaction_date": "2026-11-07"
        },
        headers=headers
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"transaction_type": "income"},
        headers=headers
    )

    assert response.status_code == 200

    account_response = client.get(
        f"/accounts/{account_id}",
        headers=headers
    )

    assert account_response.json()["balance"] == "1100.00"


def test_update_transaction_type_income_to_expense(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]
    headers = {"Authorization": f"Bearer {token}"}

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "100.00",
            "transaction_type": "income",
            "description": "Salary",
            "category": "Income",
            "transaction_date": "2026-11-07"
        },
        headers=headers
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={"transaction_type": "expense"},
        headers=headers
    )

    assert response.status_code == 200

    account_response = client.get(
        f"/accounts/{account_id}",
        headers=headers
    )

    assert account_response.json()["balance"] == "900.00"


def test_update_transaction_amount_and_type_updates_balance(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]
    headers = {"Authorization": f"Bearer {token}"}

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "100.00",
            "transaction_type": "expense",
            "description": "Purchase",
            "category": "Shopping",
            "transaction_date": "2026-11-07"
        },
        headers=headers
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.patch(
        f"/transactions/{transaction_id}",
        json={
            "amount": "200.00",
            "transaction_type": "income"
        },
        headers=headers
    )

    assert response.status_code == 200

    account_response = client.get(
        f"/accounts/{account_id}",
        headers=headers
    )

    assert account_response.json()["balance"] == "1200.00"


def test_delete_income_transaction_updates_balance(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]
    headers = {"Authorization": f"Bearer {token}"}

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "200.00",
            "transaction_type": "income",
            "description": "Salary",
            "category": "Income",
            "transaction_date": "2026-11-07"
        },
        headers=headers
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.delete(
        f"/transactions/{transaction_id}",
        headers=headers
    )

    assert response.status_code == 204

    account_response = client.get(
        f"/accounts/{account_id}",
        headers=headers
    )

    assert account_response.json()["balance"] == "1000.00"


# Test Delete a $200 expense transaction from a $1,000 account → expected balance: $1,000.
def test_delete_expense_transaction_updates_balance(
    client, authenticated_user, test_account
):
    token = authenticated_user["token"]
    account_id = test_account["id"]
    headers = {"Authorization": f"Bearer {token}"}

    create_response = client.post(
        "/transactions/",
        json={
            "account_id": account_id,
            "amount": "200.00",
            "transaction_type": "expense",
            "description": "Purchase",
            "category": "Shopping",
            "transaction_date": "2026-11-07"
        },
        headers=headers
    )

    assert create_response.status_code == 201
    transaction_id = create_response.json()["id"]

    response = client.delete(
        f"/transactions/{transaction_id}",
        headers=headers
    )

    assert response.status_code == 204

    account_response = client.get(
        f"/accounts/{account_id}",
        headers=headers
    )

    assert account_response.json()["balance"] == "1000.00"
