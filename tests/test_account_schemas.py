from datetime import datetime
import pytest
from pydantic import ValidationError
from personal_finance_api.schemas.account import AccountCreate, AccountResponse


def test_account_create_schema():
    account_create = AccountCreate(
        account_name="My Account",
        account_type="checking",
        balance=1000,
        currency="USD"
    )

    assert account_create.account_name == "My Account"
    assert account_create.account_type == "checking"
    assert account_create.balance == 1000
    assert account_create.currency == "USD"


def test_account_response_schema():
    account_response = AccountResponse(
        id=1,
        user_id=1,
        account_name="My Account",
        account_type="checking",
        balance=1000,
        currency="USD",
        created_at="2024-06-06T12:00:00"
    )

    assert account_response.id == 1
    assert account_response.user_id == 1
    assert account_response.account_name == "My Account"
    assert account_response.account_type == "checking"
    assert account_response.balance == 1000
    assert account_response.currency == "USD"
    assert account_response.created_at == datetime(2024, 6, 6, 12, 0, 0)


def test_negative_balance_rejected():
    with pytest.raises(ValidationError):
        AccountCreate(
            account_name="My Account",
            account_type="checking",
            balance=-100,
            currency="USD"
        )


def test_invalid_account_type_rejected():
    with pytest.raises(ValidationError):
        AccountCreate(
            account_name="My Account",
            account_type="invalid_type",
            balance=1000,
            currency="USD"
        )


def test_missing_account_name_rejected():
    with pytest.raises(ValidationError):
        AccountCreate(
            account_type="checking",
            balance=1000,
            currency="USD"
        )


def test_incorrect_currency_too_short_rejected():
    with pytest.raises(ValidationError):
        AccountCreate(
            account_name="My Account",
            account_type="checking",
            balance=1000,
            currency="US"
        )


def test_incorrect_currency_too_long_rejected():
    with pytest.raises(ValidationError):
        AccountCreate(
            account_name="My Account",
            account_type="checking",
            balance=1000,
            currency="USDD"
        )