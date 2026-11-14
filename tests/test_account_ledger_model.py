from personal_finance_api.models import AccountLedgerEntry


def test_account_ledger_model_declares_signed_financial_fields():
    table = AccountLedgerEntry.__table__

    assert {"account_id", "entry_type", "signed_amount", "created_at"} <= set(
        table.columns.keys()
    )
    assert table.c.signed_amount.type.precision == 12
    assert table.c.signed_amount.type.scale == 2
    assert table.c.transaction_id.nullable
    assert table.c.reverses_entry_id.nullable


def test_account_ledger_model_declares_integrity_constraints():
    table = AccountLedgerEntry.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    index_names = {index.name for index in table.indexes}

    assert {
        "check_account_ledger_entry_type",
        "check_account_ledger_entry_references",
        "check_account_ledger_entry_amount",
        "fk_account_ledger_entries_transaction_account",
        "fk_account_ledger_entries_reversal_account",
        "uq_account_ledger_entries_reversal_target",
    } <= constraint_names
    assert {
        "ix_account_ledger_entries_account_id",
        "ix_account_ledger_entries_transaction_id",
        "uq_account_ledger_entries_opening_account",
        "uq_account_ledger_entries_migration_account",
    } <= index_names


def test_transaction_model_declares_nullable_void_timestamp():
    from personal_finance_api.models import Transaction

    assert Transaction.__table__.c.voided_at.nullable


def test_account_model_declares_nullable_archive_timestamp():
    from personal_finance_api.models import Account

    assert Account.__table__.c.archived_at.nullable
