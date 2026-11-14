from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from personal_finance_api.database import get_db
from personal_finance_api.dependencies import get_current_user
from personal_finance_api.models import Account, User
from personal_finance_api.schemas.account import (
    AccountCreate,
    AccountResponse,
    AccountUpdate,
)
from personal_finance_api.services.ledger import post_account_entry

router = APIRouter()


@router.post("/", response_model=AccountResponse, status_code=201)
def create_account(
    account: AccountCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    db_account = Account(
        **account.model_dump(exclude={"balance"}),
        user_id=current_user.id,
    )

    try:
        db.add(db_account)
        db.flush()
        post_account_entry(
            db,
            account_id=db_account.id,
            entry_type="opening_balance",
            signed_amount=account.balance,
            created_by_user_id=current_user.id,
            description="Opening balance",
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(db_account)

    return db_account


@router.get("/", response_model=list[AccountResponse])
def get_accounts(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    db_accounts = db.query(Account).filter(
        Account.user_id == current_user.id
    ).all()

    return db_accounts


@router.get("/{account_id}", response_model=AccountResponse)
def get_account(
    account_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    db_account = (
        db.query(Account)
        .filter(
            Account.id == account_id,
            Account.user_id == current_user.id,
        )
        .first()
    )

    if db_account is None:
        raise HTTPException(
             status_code=404,
             detail="Account not found"
    )

    return db_account


@router.patch("/{account_id}", response_model=AccountResponse)
def update_account(
    account_id: int,
    account_update: AccountUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    update_data = account_update.model_dump(exclude_unset=True)

    if not update_data:
        raise HTTPException(
            status_code=400,
            detail="No fields provided for update"
        )

    if any(value is None for value in update_data.values()):
        raise HTTPException(
            status_code=422,
            detail="Fields cannot be null"
        )

    db_account = (
        db.query(Account)
        .filter(
            Account.id == account_id,
            Account.user_id == current_user.id,
        )
        .with_for_update()
        .populate_existing()
        .first()
    )

    if db_account is None:
        raise HTTPException(
            status_code=404,
            detail="Account not found"
        )

    try:
        requested_balance = update_data.pop("balance", None)

        for key, value in update_data.items():
            setattr(db_account, key, value)

        if requested_balance is not None:
            balance_delta = requested_balance - db_account.balance
            if balance_delta != 0:
                post_account_entry(
                    db,
                    account_id=db_account.id,
                    entry_type="balance_adjustment",
                    signed_amount=balance_delta,
                    created_by_user_id=current_user.id,
                    description="Account balance PATCH",
                )

        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(db_account)

    return db_account


@router.delete("/{account_id}", status_code=204)
def delete_account(
    account_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    db_account = db.query(Account).filter(
        Account.id == account_id,
        Account.user_id == current_user.id
    ).first()

    if db_account is None:
        raise HTTPException(
            status_code=404,
            detail="Account not found"
        )

    db.delete(db_account)
    db.commit()

    return Response(status_code=204)


