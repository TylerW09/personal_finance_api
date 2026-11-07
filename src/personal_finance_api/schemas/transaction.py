from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, ConfigDict


class TransactionCreate(BaseModel):
    account_id: int
    amount: Decimal = Field(..., gt=0)
    transaction_type: Literal["income", "expense"]
    description: str = Field(..., min_length=1, max_length=255)
    category: str = Field(..., min_length=1, max_length=100)
    transaction_date: date


class TransactionUpdate(BaseModel):
    amount: Decimal | None = Field(None, gt=0)
    transaction_type: Literal["income", "expense"] | None = None
    description: str | None = Field(None, min_length=1, max_length=255)
    category: str | None = Field(None, min_length=1, max_length=100)
    transaction_date: date | None = None


class TransactionResponse(BaseModel):
    id: int
    account_id: int
    amount: Decimal
    transaction_type: Literal["income", "expense"]
    description: str
    category: str
    transaction_date: date
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
