from personal_finance_api.models import User, Account   
from sqlalchemy.orm import Session
import pytest
from sqlalchemy.exc import IntegrityError

def test_user_accounts_relationship(session: Session):
    user = User(email="test@example.com", hashed_password="password", first_name="Test", last_name="User")
    session.add(user)
    session.commit()

    account = Account(user_id=user.id, account_name="Test Account", account_type="Checking", balance=0, currency="USD")
    session.add(account)
    session.commit()

    assert user.accounts == [account]
    assert account.user == user

def test_user_multiple_accounts_relationship(session: Session):
    user = User(email="test3@example.com", hashed_password="password", first_name="Test", last_name="User")
    session.add(user)
    session.commit()

    account1 = Account(user_id=user.id, account_name="Test Account 1", account_type="Checking", balance=0, currency="USD")
    account2 = Account(user_id=user.id, account_name="Test Account 2", account_type="Savings", balance=0, currency="USD")
    session.add(account1)
    session.add(account2)
    session.commit()

    assert len(user.accounts) == 2
    assert {account.account_name for account in user.accounts} == {
    "Test Account 1",
    "Test Account 2"
}
    assert account1.user == user
    assert account2.user == user

def test_account_requires_existing_user(session: Session):
      account = Account(user_id=999999, account_name="Test Account", account_type="Checking", balance=0, currency="USD")
      
      session.add(account)

      with pytest.raises(IntegrityError):
        session.commit()

def test_user_email_uniqueness(session: Session):
    user1 = User(email="unique@example.com", hashed_password="password", first_name="Test", last_name="User")
    session.add(user1)
    session.commit()

    user2 = User(email="unique@example.com", hashed_password="password", first_name="Test", last_name="User")
    session.add(user2)

    with pytest.raises(IntegrityError):
        session.commit()
    

    
   