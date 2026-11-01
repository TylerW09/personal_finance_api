from personal_finance_api.security import hash_password, verify_password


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
   