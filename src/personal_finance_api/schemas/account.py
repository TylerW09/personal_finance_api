from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from decimal import Decimal
from datetime import datetime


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


