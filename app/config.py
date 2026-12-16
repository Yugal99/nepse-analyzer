"""Application settings, read from environment variables / .env."""
from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

NPT = ZoneInfo("Asia/Kathmandu")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Storage
    database_url: str = "sqlite:///./data/nepse.db"

    # Email (SMTP; Gmail needs an app password: https://myaccount.google.com/apppasswords)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    alert_to_email: str = ""
    email_enabled: bool = True

    # Claude (news sentiment). Leave empty to skip sentiment scoring.
    anthropic_api_key: str = ""
    sentiment_model: str = "claude-haiku-5-5"

    # Scraping
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    )
    request_interval_sec: float = 1.0  # min delay between requests to the same host
    snapshot_dir: str = "./data/snapshots"

    # Signal engine
    buy_threshold: int = 60
    sell_threshold: int = -60
    min_turnover_for_signal: float = 1_000_000  # skip illiquid scrips (Rs)

    # Alerts
    alert_events_for_all_companies: bool = False  # False = only holdings + watchlist
    alert_ipo_for_all: bool = True  # IPO/FPO/right openings are always useful
    alert_bonus_for_all: bool = True  # bonus/cash-dividend declarations for every company
    index_move_alert_pct: float = 2.0
    scraper_failure_alert_after: int = 3

    # Web
    web_title: str = "NEPSE Analyzer"


@lru_cache
def get_settings() -> Settings:
    return Settings()
