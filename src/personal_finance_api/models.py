from sqlalchemy import Column, Integer, String, DateTime, func
from personal_finance_api.database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String, unique=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    first_name = Column(String,  nullable=False)
    last_name = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())