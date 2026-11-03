from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from personal_finance_api.database import get_db
from personal_finance_api.dependencies import get_current_user
from personal_finance_api.models import Account, User
from personal_finance_api.schemas.account import AccountCreate, AccountResponse

router = APIRouter()


@router.post("/", response_model=AccountResponse, status_code=201)
def create_account(
    account: AccountCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    db_account = Account(
        **account.model_dump(),
        user_id=current_user.id
    )

    db.add(db_account)
    db.commit()
    db.refresh(db_account)

    return db_account