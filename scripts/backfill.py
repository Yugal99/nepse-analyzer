"""Backfill historical end-of-day prices from ShareSansar, one trading date per request.

    python -m scripts.backfill --days 1100       # ~3 years (≈750 trading days, ~15-25 min)
    python -m scripts.backfill --start 2024-01-01 --end 2024-12-31

Resumable: dates already in the database are skipped. Saturdays are skipped; other
non-trading days (holidays, Fridays before April 2026, Sundays after) come back empty.
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging

from sqlalchemy import select

from app.db.models import DailyPrice
from app.db.session import init_db, session_scope
from app.ingest import upsert_prices, upsert_securities
from app.jobs import is_trading_day, now_npt
from app.scrapers.base import ScrapeError
from app.scrapers.sharesansar import ShareSansar

log = logging.getLogger("backfill")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1100)
    ap.add_argument("--start", type=dt.date.fromisoformat)
    ap.add_argument("--end", type=dt.date.fromisoformat)
    args = ap.parse_args()
    end = args.end or now_npt().date()
    start = args.start or end - dt.timedelta(days=args.days)

    init_db()
    ss = ShareSansar()
    with session_scope() as s:
        have = set(s.scalars(select(DailyPrice.date).distinct()))
    day, done, empty = end, 0, 0
    while day >= start:
        if is_trading_day(day) and day not in have:
            try:
                as_of, rows, names = ss.prices_for_date(day)
            except ScrapeError as e:
                log.warning("%s: %s", day, e)
                day -= dt.timedelta(days=1)
                continue
            if rows and as_of == day:
                with session_scope() as s:
                    upsert_securities(s, names)
                    upsert_prices(s, day, rows)
                done += 1
                log.info("%s: %d rows", day, len(rows))
            else:
                empty += 1  # public holiday / no trading
        day -= dt.timedelta(days=1)
    log.info("backfill finished: %d dates loaded, %d holidays/empty", done, empty)


if __name__ == "__main__":
    main()
