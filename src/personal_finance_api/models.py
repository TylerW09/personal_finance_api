from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import relationship

from personal_finance_api.database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String, unique=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    first_name = Column(String,  nullable=False)
    last_name = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    accounts = relationship("Account", back_populates="user")

class Account(Base):
    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    account_name = Column(String, nullable=False)
    account_type = Column(String, nullable=False)
    balance = Column(Numeric(12, 2), nullable=False, server_default="0.00")
    currency = Column(String(3), nullable=False, server_default="USD")
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    archived_at = Column(DateTime(timezone=True), nullable=True)
    user = relationship("User", back_populates="accounts")
    transactions = relationship("Transaction", back_populates="account")


class Transaction(Base):
    __tablename__ = "transactions"

    __table_args__ = (
        UniqueConstraint("id", "account_id", name="uq_transactions_id_account_id"),
        CheckConstraint("amount > 0", name="check_transaction_amount_positive"),
        CheckConstraint(
            "transaction_type IN ('income', 'expense')",
            name="check_transaction_type"
        ),
    )

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey("accounts.id"), nullable=False)
    amount = Column(Numeric(12, 2), nullable=False)
    transaction_type = Column(String, nullable=False)
    description = Column(String, nullable=False)
    category = Column(String, nullable=False)
    transaction_date = Column(Date, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    voided_at = Column(DateTime(timezone=True), nullable=True)

    account = relationship("Account", back_populates="transactions")


class AccountLedgerEntry(Base):
    __tablename__ = "account_ledger_entries"

    __table_args__ = (
        UniqueConstraint(
            "id", "account_id", name="uq_account_ledger_entries_id_account_id"
        ),
        UniqueConstraint(
            "reverses_entry_id", name="uq_account_ledger_entries_reversal_target"
        ),
        ForeignKeyConstraint(
            ["transaction_id", "account_id"],
            ["transactions.id", "transactions.account_id"],
            name="fk_account_ledger_entries_transaction_account",
            ondelete="RESTRICT",
        ),
        Index("ix_account_ledger_entries_account_id", "account_id"),
        Index(
            "ix_account_ledger_entries_transaction_id",
            "transaction_id",
            "id",
            postgresql_where=text("entry_type = 'transaction'"),
        ),
        Index(
            "uq_account_ledger_entries_opening_account",
            "account_id",
            unique=True,
            postgresql_where=text("entry_type = 'opening_balance'"),
        ),
        Index(
            "uq_account_ledger_entries_migration_account",
            "account_id",
            unique=True,
            postgresql_where=text("entry_type = 'migration_adjustment'"),
        ),
        ForeignKeyConstraint(
            ["reverses_entry_id", "account_id"],
            ["account_ledger_entries.id", "account_ledger_entries.account_id"],
            name="fk_account_ledger_entries_reversal_account",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "entry_type IN ("
            "'opening_balance', 'migration_adjustment', 'transaction', "
            "'balance_adjustment', 'reversal')",
            name="check_account_ledger_entry_type",
        ),
        CheckConstraint(
            "(entry_type = 'transaction' AND transaction_id IS NOT NULL "
            "AND reverses_entry_id IS NULL) OR "
            "(entry_type = 'reversal' AND reverses_entry_id IS NOT NULL) OR "
            "(entry_type IN ('opening_balance', 'migration_adjustment', "
            "'balance_adjustment') AND transaction_id IS NULL "
            "AND reverses_entry_id IS NULL)",
            name="check_account_ledger_entry_references",
        ),
        CheckConstraint(
            "(entry_type = 'opening_balance' AND signed_amount >= 0) OR "
            "entry_type = 'reversal' OR signed_amount <> 0",
            name="check_account_ledger_entry_amount",
        ),
        CheckConstraint(
            "entry_type <> 'balance_adjustment' OR description IS NOT NULL",
            name="check_account_ledger_adjustment_description",
        ),
        ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_account_ledger_entries_created_by_user",
            ondelete="RESTRICT",
        ),
    )

    id = Column(Integer, primary_key=True)
    account_id = Column(
        Integer,
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    entry_type = Column(String(32), nullable=False)
    signed_amount = Column(Numeric(12, 2), nullable=False)
    transaction_id = Column(Integer, nullable=True)
    reverses_entry_id = Column(Integer, nullable=True)
    created_by_user_id = Column(Integer, nullable=True)
    description = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
