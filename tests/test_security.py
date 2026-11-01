from personal_finance_api.security import (
    hash_password, verify_password, create_access_token, verify_access_token, SECRET_KEY, ALGORITHM
)
from datetime import datetime, timezone, timedelta
import jwt

def test_hash_password():
    password = "password123"
    hashed_password = hash_password(password)
    assert hashed_password != password
    assert verify_password(password, hashed_password)
    assert not verify_password("wrongpassword", hashed_password)


def test_verify_password_correct():
    password = "password123"
    hashed_password = hash_password(password)
    assert verify_password(password, hashed_password)

def test_verify_password_incorrect():
    password = "password123"
    hashed_password = hash_password(password)
    assert not verify_password("wrongpassword", hashed_password)


def test_valid_access_token_generated():
    data = {"sub": "user_id"}
    token = create_access_token(data)
    decoded = verify_access_token(token)
    assert decoded is not None
    assert decoded["sub"] == "user_id"
    assert "exp" in decoded


def test_invalid_access_token():
    token = "invalid.token.string"
    decoded = verify_access_token(token)
    assert decoded is None


def test_expired_access_token():
    expired_token = jwt.encode(
    {
        "sub": "user_id",
        "exp": datetime.now(timezone.utc) - timedelta(minutes=1)
    },
    SECRET_KEY,
    algorithm=ALGORITHM
)
    decoded = verify_access_token(expired_token)
    assert decoded is None
