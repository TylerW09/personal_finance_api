
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from personal_finance_api.models import AccountLedgerEntry

LedgerEntryType = Literal[
    "opening_balance",
    "migration_adjustment",
    "transaction",
    "balance_adjustment",
    "reversal",
]


def post_account_entry(
    db: Session,
    *,
    account_id: int,
    entry_type: LedgerEntryType,
    signed_amount: Decimal,
    created_by_user_id: int,
    description: str,
    transaction_id: int | None = None,
    reverses_entry_id: int | None = None,
) -> AccountLedgerEntry:
    """Add a ledger posting and flush it without committing the transaction."""
    entry = AccountLedgerEntry(
        account_id=account_id,
        entry_type=entry_type,
        signed_amount=signed_amount,
        created_by_user_id=created_by_user_id,
        description=description,
        transaction_id=transaction_id,
        reverses_entry_id=reverses_entry_id,
    )
    db.add(entry)
    db.flush()
    return entry
