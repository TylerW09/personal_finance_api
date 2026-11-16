from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from personal_finance_api.models import Account, User
from personal_finance_api.services.ledger import post_account_entry


def _add_account(session: Session, user: User, name: str, account_type: str) -> Account:
    account = Account(
        user_id=user.id,
        account_name=name,
        account_type=account_type,
        currency="USD",
    )
    session.add(account)
    session.flush()
    post_account_entry(
        session,
        account_id=account.id,
        entry_type="opening_balance",
        signed_amount=Decimal("0.00"),
        created_by_user_id=user.id,
        description="Model test opening balance",
    )
    return account


def test_user_accounts_relationship(session: Session):
    user = User(
        email="test@example.com",
        hashed_password="password",
        first_name="Test",
        last_name="User",
    )
    session.add(user)
    session.flush()

    account = _add_account(session, user, "Test Account", "Checking")
    session.commit()

    assert user.accounts == [account]
    assert account.user == user


def test_user_multiple_accounts_relationship(session: Session):
    user = User(
        email="test3@example.com",
        hashed_password="password",
        first_name="Test",
        last_name="User",
    )
    session.add(user)
    session.flush()

    account1 = _add_account(session, user, "Test Account 1", "Checking")
    account2 = _add_account(session, user, "Test Account 2", "Savings")
    session.commit()

    assert len(user.accounts) == 2
    assert {account.account_name for account in user.accounts} == {
        "Test Account 1",
        "Test Account 2",
    }
    assert account1.user == user
    assert account2.user == user


def test_account_requires_existing_user(session: Session):
    account = Account(
        user_id=999999,
        account_name="Test Account",
        account_type="Checking",
        currency="USD",
    )
    session.add(account)

    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_user_email_uniqueness(session: Session):
    user1 = User(
        email="unique@example.com",
        hashed_password="password",
        first_name="Test",
        last_name="User",
    )
    session.add(user1)
    session.commit()

    user2 = User(
        email="unique@example.com",
        hashed_password="password",
        first_name="Test",
        last_name="User",
    )
    session.add(user2)

    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
