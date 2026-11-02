from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from personal_finance_api.database import get_db
from personal_finance_api.models import User
from personal_finance_api.schemas.user import UserCreate, UserResponse, UserLogin, Token
from personal_finance_api.security import hash_password, verify_password, create_access_token
from personal_finance_api.dependencies import get_current_user  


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


@router.post("/login", response_model=Token)
def login_user(
    user: UserLogin,
    db: Session = Depends(get_db)
):
    db_user = db.query(User).filter(
        User.email == user.email
    ).first()

    if not db_user or not verify_password(user.password, db_user.hashed_password):
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"}
        )

    access_token = create_access_token(data={"sub": str(db_user.id)})
    return {"access_token": access_token, "token_type": "bearer"}


@router.get("/me", response_model=UserResponse)
def get_current_user_info(
    current_user: User = Depends(get_current_user)
):
    return current_user