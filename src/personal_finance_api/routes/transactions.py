# FastAPI evaluates Depends defaults as dependency declarations.
# ruff: noqa: B008

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from personal_finance_api.database import get_db
from personal_finance_api.dependencies import get_current_user
from personal_finance_api.models import (
    Account,
    AccountLedgerEntry,
    Transaction,
    User,
)
from personal_finance_api.schemas.transaction import (
    TransactionCreate,
    TransactionResponse,
    TransactionUpdate,
)
from personal_finance_api.services.ledger import post_account_entry

router = APIRouter()


def _signed_transaction_amount(amount: Decimal, transaction_type: str) -> Decimal:
    return amount if transaction_type == "income" else -amount


def _find_current_transaction_entry(
    db: Session, transaction_id: int
) -> AccountLedgerEntry:
    reversed_entry_ids = select(AccountLedgerEntry.reverses_entry_id).where(
        AccountLedgerEntry.entry_type == "reversal"
    )
    entry = (
        db.query(AccountLedgerEntry)
        .filter(
            AccountLedgerEntry.transaction_id == transaction_id,
            AccountLedgerEntry.entry_type == "transaction",
            ~AccountLedgerEntry.id.in_(reversed_entry_ids),
        )
        .order_by(AccountLedgerEntry.id.desc())
        .first()
    )
    if entry is None:
        raise RuntimeError("Transaction has no unreversed ledger posting")
    return entry


def _reverse_transaction_entry(
    db: Session,
    *,
    transaction: Transaction,
    user_id: int,
) -> None:
    current_entry = _find_current_transaction_entry(db, transaction.id)
    post_account_entry(
        db,
        account_id=transaction.account_id,
        entry_type="reversal",
        signed_amount=-current_entry.signed_amount,
        created_by_user_id=user_id,
        description="Transaction correction reversal",
        transaction_id=transaction.id,
        reverses_entry_id=current_entry.id,
    )


def _locked_owned_transaction(
    db: Session,
    *,
    transaction_id: int,
    user_id: int,
) -> Transaction:
    # This first lookup discovers identifiers only. The private database helper
    # locks the active-posting slot before the account and transaction rows.
    account_id = (
        db.query(Transaction.account_id)
        .join(Account, Account.id == Transaction.account_id)
        .filter(
            Transaction.id == transaction_id,
            Transaction.voided_at.is_(None),
            Account.user_id == user_id,
        )
        .scalar()
    )
    if account_id is None:
        raise HTTPException(status_code=404, detail="Transaction not found")

    db.execute(
        text("SELECT lock_active_transaction_posting(:transaction_id)"),
        {"transaction_id": transaction_id},
    )

    account = (
        db.query(Account)
        .filter(Account.id == account_id, Account.user_id == user_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if account.archived_at is not None:
        raise HTTPException(status_code=409, detail="Account is archived")

    # Re-read after slot and account locks. FOR UPDATE serializes edits, and
    # the active-row predicate prevents duplicate voids after a competing commit.
    transaction = (
        db.query(Transaction)
        .filter(
            Transaction.id == transaction_id,
            Transaction.account_id == account.id,
            Transaction.voided_at.is_(None),
        )
        .with_for_update()
        .populate_existing()
        .first()
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return transaction


@router.post("/", response_model=TransactionResponse, status_code=201)
def create_transaction(
    transaction: TransactionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # This is an ownership precheck only. The ledger trigger acquires the
    # active-slot lock first, then locks and validates the account before the
    # transaction row; holding an account lock here would invert that order.
    account = (
        db.query(Account)
        .filter(
            Account.id == transaction.account_id,
            Account.user_id == current_user.id,
            Account.archived_at.is_(None),
        )
        .first()
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")

    db_transaction = Transaction(**transaction.model_dump())
    try:
        db.add(db_transaction)
        db.flush()
        post_account_entry(
            db,
            account_id=account.id,
            entry_type="transaction",
            signed_amount=_signed_transaction_amount(
                transaction.amount, transaction.transaction_type
            ),
            created_by_user_id=current_user.id,
            description="Transaction posting",
            transaction_id=db_transaction.id,
        )
        db.commit()
    except Exception as error:
        db.rollback()
        if "Archived accounts cannot receive ledger entries" in str(error):
            raise HTTPException(status_code=404, detail="Account not found") from error
        raise

    db.refresh(db_transaction)
    return db_transaction


@router.get("/", response_model=list[TransactionResponse])
def get_transactions(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return (
        db.query(Transaction)
        .join(Account)
        .filter(
            Account.user_id == current_user.id,
            Transaction.voided_at.is_(None),
        )
        .all()
    )


@router.get("/{transaction_id}", response_model=TransactionResponse)
def get_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    transaction = (
        db.query(Transaction)
        .join(Account)
        .filter(
            Transaction.id == transaction_id,
            Transaction.voided_at.is_(None),
            Account.user_id == current_user.id,
        )
        .first()
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return transaction


@router.patch("/{transaction_id}", response_model=TransactionResponse)
def update_transaction(
    transaction_id: int,
    transaction_update: TransactionUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    update_data = transaction_update.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")
    for key, value in update_data.items():
        if value is None:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{key}' cannot be None",
            )

    transaction = _locked_owned_transaction(
        db,
        transaction_id=transaction_id,
        user_id=current_user.id,
    )
    old_financial_state = (transaction.amount, transaction.transaction_type)
    requested_financial_state = (
        update_data.get("amount", transaction.amount),
        update_data.get("transaction_type", transaction.transaction_type),
    )
    financial_state_changed = requested_financial_state != old_financial_state

    try:
        if financial_state_changed:
            _reverse_transaction_entry(
                db,
                transaction=transaction,
                user_id=current_user.id,
            )

        for key, value in update_data.items():
            setattr(transaction, key, value)
        db.flush()

        if financial_state_changed:
            post_account_entry(
                db,
                account_id=transaction.account_id,
                entry_type="transaction",
                signed_amount=_signed_transaction_amount(
                    transaction.amount, transaction.transaction_type
                ),
                created_by_user_id=current_user.id,
                description="Updated transaction posting",
                transaction_id=transaction.id,
            )

        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(transaction)
    return transaction


@router.delete("/{transaction_id}", status_code=204)
def delete_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    transaction = _locked_owned_transaction(
        db,
        transaction_id=transaction_id,
        user_id=current_user.id,
    )

    try:
        _reverse_transaction_entry(
            db,
            transaction=transaction,
            user_id=current_user.id,
        )
        transaction.voided_at = datetime.now(UTC)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return Response(status_code=204)
