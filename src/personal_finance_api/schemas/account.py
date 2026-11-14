from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class AccountCreate(BaseModel):
    account_name: str = Field(..., min_length=1, max_length=255)
    account_type: Literal["checking", "savings", "credit","Investment"]
    balance: Decimal = Field(..., ge=0)
    currency: str = Field(..., min_length=3, max_length=3)


class AccountResponse(BaseModel):
    id: int
    user_id: int
    account_name: str
    account_type: str
    balance: Decimal
    currency: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class AccountUpdate(BaseModel):
    account_name: Optional[str] = Field(None, min_length=1, max_length=255)
    account_type: Optional[Literal["checking", "savings", "credit", "investment"]] = None
    balance: Optional[Decimal] = Field(None, ge=0)
    currency: Optional[str] = Field(None, min_length=3, max_length=3)


class AccountReconciliationResponse(BaseModel):
    account_id: int
    account_name: str
    cached_balance: Decimal
    ledger_balance: Decimal
    difference: Decimal


