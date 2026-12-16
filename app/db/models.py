"""Database schema. All dates are Nepal trading dates; timestamps are stored in UTC."""
from __future__ import annotations

import datetime as dt
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Security(Base):
    __tablename__ = "securities"
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    sector: Mapped[str | None] = mapped_column(String(100))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class DailyPrice(Base):
    __tablename__ = "daily_prices"
    __table_args__ = (UniqueConstraint("symbol", "date", name="uq_daily_symbol_date"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    ltp: Mapped[float | None] = mapped_column(Float)
    vwap: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    prev_close: Mapped[float | None] = mapped_column(Float)
    turnover: Mapped[float | None] = mapped_column(Float)
    trades: Mapped[int | None] = mapped_column(Integer)
    high_52w: Mapped[float | None] = mapped_column(Float)
    low_52w: Mapped[float | None] = mapped_column(Float)


class IndexValue(Base):
    __tablename__ = "index_values"
    __table_args__ = (UniqueConstraint("name", "date", name="uq_index_name_date"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(60), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    value: Mapped[float] = mapped_column(Float)
    change_pct: Mapped[float | None] = mapped_column(Float)
    turnover: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class News(Base):
    __tablename__ = "news"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(600), unique=True)
    source: Mapped[str] = mapped_column(String(60))
    title: Mapped[str] = mapped_column(String(500))
    body: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[dt.date | None] = mapped_column(Date, index=True)
    scraped_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Filled by analysis.sentiment
    sentiment: Mapped[float | None] = mapped_column(Float)  # -1..1
    impact: Mapped[float | None] = mapped_column(Float)  # 0..1
    summary: Mapped[str | None] = mapped_column(Text)
    symbols: Mapped[list | None] = mapped_column(JSON)
    analyzed: Mapped[bool] = mapped_column(Boolean, default=False)


class EventType(StrEnum):
    IPO = "IPO"
    FPO = "FPO"
    RIGHT = "RIGHT"
    IPO_LOCAL = "IPO_LOCAL"
    IPO_MIGRANT = "IPO_MIGRANT"
    MUTUAL_FUND = "MUTUAL_FUND"
    DEBENTURE = "DEBENTURE"
    BONUS = "BONUS"
    CASH_DIVIDEND = "CASH_DIVIDEND"
    BOOK_CLOSE = "BOOK_CLOSE"
    AGM = "AGM"
    AUCTION = "AUCTION"
    OTHER = "OTHER"


class CorporateEvent(Base):
    __tablename__ = "corporate_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), unique=True)  # stable hash for dedupe
    type: Mapped[str] = mapped_column(String(20), index=True)
    symbol: Mapped[str | None] = mapped_column(String(20), index=True)
    company: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(600))
    announced_on: Mapped[dt.date | None] = mapped_column(Date)
    open_date: Mapped[dt.date | None] = mapped_column(Date)
    close_date: Mapped[dt.date | None] = mapped_column(Date)
    book_close_date: Mapped[dt.date | None] = mapped_column(Date)
    bonus_pct: Mapped[float | None] = mapped_column(Float)
    cash_pct: Mapped[float | None] = mapped_column(Float)
    ratio: Mapped[str | None] = mapped_column(String(40))
    units: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str | None] = mapped_column(String(20))  # upcoming/open/closed/coming_soon
    issue_manager: Mapped[str | None] = mapped_column(String(255))
    source: Mapped[str] = mapped_column(String(60))
    source_url: Mapped[str | None] = mapped_column(String(600))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    applied_to_portfolio: Mapped[bool] = mapped_column(Boolean, default=False)


class Signal(Base):
    __tablename__ = "signals"
    __table_args__ = (UniqueConstraint("symbol", "date", name="uq_signal_symbol_date"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    score: Mapped[float] = mapped_column(Float)
    action: Mapped[str] = mapped_column(String(10))  # BUY / SELL / HOLD
    close: Mapped[float | None] = mapped_column(Float)
    stop_loss: Mapped[float | None] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    components: Mapped[dict] = mapped_column(JSON, default=dict)


class TxnType(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    IPO = "IPO"
    FPO = "FPO"
    RIGHT = "RIGHT"
    BONUS = "BONUS"
    AUCTION = "AUCTION"
    MERGER_IN = "MERGER_IN"
    MERGER_OUT = "MERGER_OUT"


class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    type: Mapped[str] = mapped_column(String(12))
    quantity: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float, default=0.0)  # per share
    # Fees are auto-calculated for BUY/SELL if left None
    commission: Mapped[float | None] = mapped_column(Float)
    sebon_fee: Mapped[float | None] = mapped_column(Float)
    dp_charge: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(String(255))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("corporate_events.id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CashDividend(Base):
    __tablename__ = "cash_dividends"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    amount: Mapped[float] = mapped_column(Float)  # net amount received
    note: Mapped[str | None] = mapped_column(String(255))


class WatchItem(Base):
    __tablename__ = "watchlist"
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    target_price: Mapped[float | None] = mapped_column(Float)
    stop_price: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(String(255))
    added_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AlertSent(Base):
    __tablename__ = "alerts_sent"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(200), unique=True)
    kind: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(300))
    sent_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    delivered: Mapped[bool] = mapped_column(Boolean, default=True)


class ScraperRun(Base):
    __tablename__ = "scraper_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(60), index=True)
    started_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    ok: Mapped[bool] = mapped_column(Boolean)
    items: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
