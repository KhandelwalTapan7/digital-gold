# app/main.py
import os
import random
import enum
from datetime import datetime, timezone
from typing import Optional, List

from fastapi import FastAPI, Depends, HTTPException, Security
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel, Field, PositiveFloat
from sqlalchemy import (
    create_engine, Column, Integer, Float, String, DateTime, Enum, ForeignKey
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

# =======================
# Config & Security
# =======================
API_KEY = os.getenv("API_KEY", "dev-key-123")  # set a strong key in env for prod
DB_URL = os.getenv("DATABASE_URL", "sqlite:///./db.sqlite3")

API_KEY_NAME = "x-api-key"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=False)

def require_key(api_key: Optional[str] = Security(api_key_header)):
    if api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid API key")

# =======================
# Database
# =======================
Base = declarative_base()
engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {}
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

class TxType(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    wallet_inr = Column(Float, default=0.0)
    grams = Column(Float, default=0.0)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

class Transaction(Base):
    __tablename__ = "transactions"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    tx_type = Column(Enum(TxType), nullable=False)
    grams = Column(Float, nullable=False)
    price_per_gram = Column(Float, nullable=False)
    total_in_inr = Column(Float, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

Base.metadata.create_all(engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# =======================
# Schemas
# =======================
class CreateUserIn(BaseModel):
    name: str = Field(..., min_length=1)
    initial_wallet_inr: float = Field(0, ge=0)

class UserOut(BaseModel):
    id: int
    name: str
    wallet_inr: float
    grams: float

class TopupIn(BaseModel):
    user_id: int
    amount_in_inr: PositiveFloat

class TradeIn(BaseModel):
    user_id: int
    grams: PositiveFloat
    price: Optional[PositiveFloat] = None  # optional override

class TxOut(BaseModel):
    id: int
    tx_type: TxType
    grams: float
    price_per_gram: float
    total_in_inr: float
    created_at: datetime

class PortfolioOut(BaseModel):
    user_id: int
    wallet_inr: float
    grams: float
    mark_price_inr_per_g: float
    mark_to_market_inr: float

class PriceOut(BaseModel):
    price_inr_per_g: float

# =======================
# App
# =======================
app = FastAPI(
    title="Digital Gold Mini Backend",
    version="1.0.0",
    swagger_ui_parameters={"persistAuthorization": True}
)

def price_now() -> float:
    # Simulated INR/gram price band
    return round(random.uniform(5800, 7200), 2)

@app.get("/")
def root():
    return {"message": "Digital Gold API is running. See /docs"}

@app.get("/health")
def health():
    return {"status": "ok"}

# -------- Users --------
@app.post("/users", dependencies=[Depends(require_key)], response_model=UserOut)
def create_user(payload: CreateUserIn, db: Session = Depends(get_db)):
    u = User(name=payload.name, wallet_inr=payload.initial_wallet_inr, grams=0.0)
    db.add(u)
    db.commit()
    db.refresh(u)
    return UserOut(id=u.id, name=u.name, wallet_inr=u.wallet_inr, grams=u.grams)

@app.post("/topup", dependencies=[Depends(require_key)])
def topup_wallet(payload: TopupIn, db: Session = Depends(get_db)):
    u = db.get(User, payload.user_id)
    if not u:
        raise HTTPException(404, "User not found")
    u.wallet_inr += payload.amount_in_inr
    db.commit()
    return {"message": "Wallet topped up", "wallet_inr": u.wallet_inr}

# -------- Price --------
@app.get("/price", dependencies=[Depends(require_key)], response_model=PriceOut)
def get_price():
    return PriceOut(price_inr_per_g=price_now())

# -------- Trades --------
@app.post("/buy-gold", dependencies=[Depends(require_key)], response_model=TxOut)
def buy_gold(payload: TradeIn, db: Session = Depends(get_db)):
    u = db.get(User, payload.user_id)
    if not u:
        raise HTTPException(404, "User not found")
    p = payload.price or price_now()
    total = round(p * payload.grams, 2)
    if u.wallet_inr < total:
        raise HTTPException(400, f"Insufficient balance. Need {total}, have {u.wallet_inr}")
    u.wallet_inr -= total
    u.grams += payload.grams
    tx = Transaction(
        user_id=u.id, tx_type=TxType.BUY, grams=payload.grams,
        price_per_gram=p, total_in_inr=total
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return TxOut(
        id=tx.id, tx_type=tx.tx_type, grams=tx.grams,
        price_per_gram=tx.price_per_gram, total_in_inr=tx.total_in_inr,
        created_at=tx.created_at
    )

@app.post("/sell-gold", dependencies=[Depends(require_key)], response_model=TxOut)
def sell_gold(payload: TradeIn, db: Session = Depends(get_db)):
    u = db.get(User, payload.user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if u.grams < payload.grams:
        raise HTTPException(400, f"Insufficient holdings. Trying to sell {payload.grams}g, have {u.grams}g")
    p = payload.price or price_now()
    total = round(p * payload.grams, 2)
    u.grams -= payload.grams
    u.wallet_inr += total
    tx = Transaction(
        user_id=u.id, tx_type=TxType.SELL, grams=payload.grams,
        price_per_gram=p, total_in_inr=total
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return TxOut(
        id=tx.id, tx_type=tx.tx_type, grams=tx.grams,
        price_per_gram=tx.price_per_gram, total_in_inr=tx.total_in_inr,
        created_at=tx.created_at
    )

# -------- Views --------
@app.get("/portfolio/{user_id}", dependencies=[Depends(require_key)], response_model=PortfolioOut)
def portfolio(user_id: int, db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    mark = price_now()
    return PortfolioOut(
        user_id=u.id,
        wallet_inr=u.wallet_inr,
        grams=u.grams,
        mark_price_inr_per_g=mark,
        mark_to_market_inr=round(u.grams * mark, 2),
    )

@app.get("/transactions/{user_id}", dependencies=[Depends(require_key)], response_model=List[TxOut])
def transactions(user_id: int, db: Session = Depends(get_db)):
    if not db.get(User, user_id):
        raise HTTPException(404, "User not found")
    rows = (
        db.query(Transaction)
        .filter(Transaction.user_id == user_id)
        .order_by(Transaction.created_at.desc())
        .all()
    )
    return [
        TxOut(
            id=r.id,
            tx_type=r.tx_type,
            grams=r.grams,
            price_per_gram=r.price_per_gram,
            total_in_inr=r.total_in_inr,
            created_at=r.created_at,
        )
        for r in rows
    ]
