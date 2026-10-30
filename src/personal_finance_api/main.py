from fastapi import FastAPI
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.orm import Session
from personal_finance_api.database import get_db

app = FastAPI()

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
    
