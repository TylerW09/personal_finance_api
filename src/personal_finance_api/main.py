from fastapi import FastAPI
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.orm import Session
from personal_finance_api.database import get_db
from personal_finance_api.routes import users
from personal_finance_api.routes import accounts
from personal_finance_api.routes import transactions

app = FastAPI()


app.include_router(
    users.router, 
    prefix="/users", 
    tags=["users"]
)

app.include_router(
    transactions.router,
    prefix="/transactions",
    tags=["transactions"]
)

app.include_router(
    accounts.router, 
    prefix="/accounts", 
    tags=["accounts"]
)

@app.get("/health")
def health_check():
    return {"status": "ok"}

@app.get("/db-test")
def database_test(db: Session = Depends(get_db)):
    result = db.execute(text("SELECT 1")).fetchone()

    if result:
        return {"status": "Database connection successful"}
    else:
        return {"status": "Database connection failed"}



    
