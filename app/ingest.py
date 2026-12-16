"""Persist scraper output. Dialect-agnostic upserts (works on SQLite and PostgreSQL)."""
from __future__ import annotations

import datetime as dt
import logging
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CorporateEvent, DailyPrice, IndexValue, News, ScraperRun, Security

log = logging.getLogger(__name__)


def upsert_securities(s: Session, names: dict[str, str]) -> None:
    existing = {sec.symbol: sec for sec in s.scalars(select(Security))}
    for sym, name in names.items():
        if sym in existing:
            if name and existing[sym].name != name:
                existing[sym].name = name
        else:
            s.add(Security(symbol=sym, name=name))


def upsert_prices(s: Session, day: dt.date, rows: list[dict[str, Any]]) -> int:
    existing = {p.symbol: p for p in s.scalars(select(DailyPrice).where(DailyPrice.date == day))}
    for r in rows:
        obj = existing.get(r["symbol"])
        if obj is None:
            s.add(DailyPrice(date=day, **r))
        else:
            for k, v in r.items():
                setattr(obj, k, v)
    return len(rows)


def upsert_indices(s: Session, day: dt.date, rows: list[dict[str, Any]]) -> int:
    existing = {i.name: i for i in s.scalars(select(IndexValue).where(IndexValue.date == day))}
    for r in rows:
        obj = existing.get(r["name"])
        if obj is None:
            s.add(IndexValue(date=day, **r))
        else:
            obj.value, obj.change_pct, obj.turnover = r["value"], r.get("change_pct"), r.get("turnover")
            obj.updated_at = dt.datetime.now(dt.timezone.utc)
    return len(rows)


@dataclass
class EventChange:
    event: CorporateEvent
    is_new: bool
    changed: dict[str, tuple[Any, Any]] = field(default_factory=dict)


_EVENT_FIELDS = (
    "type", "symbol", "company", "title", "announced_on", "open_date", "close_date",
    "book_close_date", "bonus_pct", "cash_pct", "ratio", "units", "price", "status",
    "issue_manager", "source", "source_url",
)


def upsert_event(s: Session, data: dict[str, Any]) -> EventChange:
    obj = s.scalar(select(CorporateEvent).where(CorporateEvent.uid == data["uid"]))
    clean = {k: data.get(k) for k in _EVENT_FIELDS if k in data}
    if obj is None:
        obj = CorporateEvent(uid=data["uid"], **clean)
        s.add(obj)
        s.flush()
        return EventChange(obj, True)
    changed = {}
    for k, v in clean.items():
        old = getattr(obj, k)
        if v is not None and old != v:
            changed[k] = (old, v)
            setattr(obj, k, v)
    return EventChange(obj, False, changed)


def upsert_news(s: Session, items: list[dict[str, Any]]) -> list[News]:
    """Insert unseen articles; returns the new ones."""
    urls = [i["url"] for i in items]
    seen = set(s.scalars(select(News.url).where(News.url.in_(urls)))) if urls else set()
    new = []
    for i in items:
        if i["url"] in seen:
            continue
        seen.add(i["url"])
        n = News(
            url=i["url"], source=i["source"], title=i["title"][:500],
            body=i.get("body"), published_at=i.get("published_at"),
        )
        s.add(n)
        new.append(n)
    return new


@contextmanager
def tracked_run(s: Session, source: str) -> Iterator[dict]:
    """Record a scraper_runs row around a scrape. Usage:
        with tracked_run(s, "sharesansar.prices") as run: ...; run["items"] = n
    Exceptions are recorded and re-raised.
    """
    info = {"items": 0}
    t0 = time.monotonic()
    try:
        yield info
    except Exception as e:
        s.rollback()
        s.add(ScraperRun(source=source, ok=False, items=0,
                         error=f"{e}\n{traceback.format_exc()[-1500:]}",
                         duration_ms=int((time.monotonic() - t0) * 1000)))
        s.commit()
        raise
    else:
        s.add(ScraperRun(source=source, ok=True, items=info["items"],
                         duration_ms=int((time.monotonic() - t0) * 1000)))
        s.commit()


def consecutive_failures(s: Session, source: str) -> int:
    runs = s.scalars(
        select(ScraperRun).where(ScraperRun.source == source).order_by(ScraperRun.id.desc()).limit(20)
    )
    n = 0
    for r in runs:
        if r.ok:
            break
        n += 1
    return n
