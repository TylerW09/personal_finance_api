import pytest
from pydantic import ValidationError
from personal_finance_api.schemas.user import UserCreate, UserResponse
from sqlalchemy.orm import Session
from personal_finance_api.models import User

def test_user_create_valid_email():
    user = UserCreate(
        email="test@example.com",
        password="password123",
        first_name="John",
        last_name="Doe"
    )
    assert user.email == "test@example.com"
    assert user.password == "password123"
    assert user.first_name == "John"
    assert user.last_name == "Doe"


def test_user_create_invalid_email():
    with pytest.raises(ValidationError):
        UserCreate(
            email="invalid-email",
            password="password123",
            first_name="John",
            last_name="Doe"
        )

def test_user_create_password_minimum_length():
    user = UserCreate(
        email="test@example.com",
        password="password123",
        first_name="John",
        last_name="Doe"
    )
    assert user.password == "password123"


def test_user_create_password_too_short():
    with pytest.raises(ValidationError):
        UserCreate(
            email="test@example.com",
            password="short",
            first_name="John",
            last_name="Doe"
        )


def test_user_response_valid_data():
    user_response = UserResponse(
        id=1,
        email="test@example.com",
        first_name="John",
        last_name="Doe"
    )
    assert user_response.id == 1
    assert user_response.email == "test@example.com"
    assert user_response.first_name == "John"
    assert user_response.last_name == "Doe"


def test_user_response_excludes_password():
    user_response = UserResponse(
        id=1,
        email="test@example.com",
        first_name="John",
        last_name="Doe"
    )
    assert "password" not in UserResponse.model_fields
    assert "hashed_password" not in UserResponse.model_fields


def test_user_response_from_sqlalchemy_model(session: Session):
    user_model = User(
        email="test@example.com",
        first_name="John",
        last_name="Doe",
        hashed_password="temporary_hash"
    )
    session.add(user_model)
    session.commit()
    user_response = UserResponse.model_validate(user_model)
    assert user_response.id == user_model.id
    assert user_response.email == user_model.email
    assert user_response.first_name == user_model.first_name
    assert user_response.last_name == user_model.last_name
    assert "hashed_password" not in UserResponse.model_fields    
   
