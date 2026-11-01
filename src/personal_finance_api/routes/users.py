from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from personal_finance_api.database import get_db
from personal_finance_api.models import User
from personal_finance_api.schemas.user import UserCreate, UserResponse
from personal_finance_api.security import hash_password

router = APIRouter()


@router.post("/register", response_model=UserResponse, status_code=201)
def register_user(
    user: UserCreate,
    db: Session = Depends(get_db)
):
    
    existing_user = db.query(User).filter(
    User.email == user.email
).first()

    if existing_user:
        raise HTTPException(
        status_code=409,
        detail="Email address is already registered"
    )

    hashed_password = hash_password(user.password)

    db_user = User(
        email=user.email,
        hashed_password=hashed_password,
        first_name=user.first_name,
        last_name=user.last_name
    )

    db.add(db_user)

    try:
        db.commit()
        db.refresh(db_user)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Email address is already registered"
        )

    return db_user