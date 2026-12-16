"""ShareSansar: daily prices (live + historical by date), indices, IPO/FPO/right issues, news.

Endpoints were verified against the live site (Dec 2026). If ShareSansar changes its markup,
the parse_* functions fail loudly, a snapshot is saved, and the scraper health alert fires.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.db.models import EventType
from app.scrapers.base import BaseScraper, ScrapeError, parse_date, parse_num, stable_uid, strip_tags

BASE = "https://www.sharesansar.com"

# Header text on the today-share-price table -> our field name
PRICE_COLUMNS = {
    "Symbol": "symbol",
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "LTP": "ltp",
    "VWAP": "vwap",
    "Vol": "volume",
    "Prev. Close": "prev_close",
    "Turnover": "turnover",
    "Trans.": "trades",
    "52 Weeks High": "high_52w",
    "52 Weeks Low": "low_52w",
}

# existing-issues AJAX "type" -> event type
ISSUE_TYPES: dict[int, EventType] = {
    1: EventType.IPO,
    2: EventType.FPO,
    3: EventType.RIGHT,
    4: EventType.MUTUAL_FUND,
    5: EventType.IPO_LOCAL,
    7: EventType.DEBENTURE,
    8: EventType.IPO_MIGRANT,
}
ISSUE_STATUS = {-2: "coming_soon", -1: "upcoming", 0: "open", 1: "closed"}


# -- Pure parsers (unit-tested against fixtures) -------------------------------------------
def parse_price_table(html: str) -> tuple[dt.date | None, list[dict[str, Any]], dict[str, str]]:
    """Returns (as_of_date, rows, {symbol: company_name})."""
    tree = HTMLParser(html)
    as_of = None
    for h5 in tree.css("h5"):
        if "As of" in h5.text():
            span = h5.css_first("span")
            as_of = parse_date(span.text() if span else None)
            break
    table = tree.css_first("table#headFixed")
    if table is None:
        raise ScrapeError("price table#headFixed not found")
    headers = [th.text(strip=True) for th in table.css("thead th")]
    idx = {PRICE_COLUMNS[h]: i for i, h in enumerate(headers) if h in PRICE_COLUMNS}
    missing = {"symbol", "close"} - idx.keys()
    if missing:
        raise ScrapeError(f"price table missing columns: {missing}")
    rows: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    for tr in table.css("tbody tr"):
        tds = tr.css("td")
        if len(tds) < len(headers):
            continue
        rec: dict[str, Any] = {}
        for field, i in idx.items():
            if field == "symbol":
                a = tds[i].css_first("a")
                rec["symbol"] = tds[i].text(strip=True)
                if a is not None and a.attributes.get("title"):
                    names[rec["symbol"]] = htmllib.unescape(a.attributes["title"])
            else:
                rec[field] = parse_num(tds[i].text(strip=True))
        if rec.get("symbol") and rec.get("close"):
            if rec.get("trades") is not None:
                rec["trades"] = int(rec["trades"])
            rows.append(rec)
    return as_of, rows, names


def parse_indices(html: str) -> list[dict[str, Any]]:
    """Index cards on /market: name, value, % change, turnover."""
    tree = HTMLParser(html)
    out = []
    for card in tree.css("div.mu-list"):
        h4 = card.css_first("h4")
        val = card.css_first(".mu-value")
        if not h4 or not val:
            continue
        pct = card.css_first(".mu-percent")
        turnover = card.css_first(".mu-price")
        value = parse_num(val.text())
        if value is None:
            continue
        out.append(
            {
                "name": h4.text(strip=True),
                "value": value,
                "change_pct": parse_num(pct.text()) if pct else None,
                "turnover": parse_num(turnover.text()) if turnover else None,
            }
        )
    # The slider repeats cards; keep first occurrence per name
    seen, uniq = set(), []
    for r in out:
        if r["name"] not in seen:
            seen.add(r["name"])
            uniq.append(r)
    return uniq


def _link_text(fragment: str | None) -> str:
    return htmllib.unescape(strip_tags(fragment))


def parse_issues_json(payload: dict, issue_type: int) -> list[dict[str, Any]]:
    etype = ISSUE_TYPES.get(issue_type, EventType.OTHER)
    events = []
    for row in payload.get("data", []):
        comp = row.get("company") or {}
        symbol = _link_text(comp.get("symbol")) or None
        company = _link_text(comp.get("companyname")) or None
        open_d = parse_date(row.get("opening_date"))
        close_d = parse_date(row.get("closing_date"))
        status = ISSUE_STATUS.get(row.get("status"), str(row.get("status")))
        units = parse_num(row.get("total_units"))
        price = parse_num(row.get("issue_price"))
        title = f"{etype.value.replace('_', ' ')}: {company or symbol} — {units:,.0f} units @ Rs {price:g}" if units and price else f"{etype.value}: {company or symbol}"
        events.append(
            {
                # Dates are deliberately NOT part of the uid: a "coming soon" row that later
                # gets opening dates updates in place (see ingest.upsert_event).
                "uid": stable_uid("ss-issue", etype.value, symbol, units, price),
                "type": etype.value,
                "symbol": symbol,
                "company": company,
                "title": title,
                "open_date": open_d,
                "close_date": close_d,
                "units": units,
                "price": price,
                "ratio": row.get("ratio_value"),
                "status": status,
                "issue_manager": row.get("issue_manager"),
                "source": "sharesansar",
                "source_url": row.get("announcement_link") or f"{BASE}/existing-issues",
            }
        )
    return events


def parse_news_list(html: str) -> list[dict[str, Any]]:
    tree = HTMLParser(html)
    items = []
    for div in tree.css("div.featured-news-list"):
        a = div.css_first("a[title]") or div.css_first("a")
        h4 = div.css_first("h4.featured-news-title")
        date_span = div.css_first("span.text-org")
        if not a or not a.attributes.get("href"):
            continue
        items.append(
            {
                "url": a.attributes["href"],
                "title": (h4.text(strip=True) if h4 else a.attributes.get("title", "")).strip(),
                "published_at": parse_date(date_span.text(strip=True) if date_span else None),
                "source": "sharesansar",
            }
        )
    return items


def parse_news_body(html: str) -> str:
    tree = HTMLParser(html)
    node = tree.css_first("#newsdetail-content")
    if node is None:
        return ""
    paras = [p.text(strip=True) for p in node.css("p")]
    text = "\n".join(p for p in paras if p) or node.text(strip=True)
    return re.sub(r"\n{3,}", "\n\n", text)


# -- Scraper -------------------------------------------------------------------------------
class ShareSansar(BaseScraper):
    name = "sharesansar"

    def today_prices(self) -> tuple[dt.date | None, list[dict], dict[str, str]]:
        r = self.get(f"{BASE}/today-share-price")
        try:
            return parse_price_table(r.text)
        except ScrapeError:
            self.snapshot("today-price", r.text)
            raise

    def prices_for_date(self, day: dt.date) -> tuple[dt.date | None, list[dict], dict[str, str]]:
        """Historical end-of-day prices for one date (used by the backfill)."""
        def post(token: str):
            return self.post(
                f"{BASE}/ajaxtodayshareprice",
                data={"_token": token, "sector": "all_sec", "date": day.isoformat()},
                headers={"X-Requested-With": "XMLHttpRequest", "X-CSRF-TOKEN": token},
                retries=1,
            )

        token = getattr(self, "_csrf", None) or self._refresh_csrf()
        try:
            r = post(token)
        except ScrapeError:  # token/session expired (HTTP 419) -> refresh once
            r = post(self._refresh_csrf())
        if "headFixed" not in r.text:
            return None, [], {}  # holiday / no trading
        return parse_price_table(r.text)

    def _refresh_csrf(self) -> str:
        page = self.get(f"{BASE}/today-share-price")
        m = re.search(r'name="_token" content="([^"]+)"', page.text)
        if not m:
            self.snapshot("token", page.text)
            raise ScrapeError("CSRF token not found on today-share-price")
        self._csrf = m.group(1)
        return self._csrf

    def indices(self) -> list[dict]:
        r = self.get(f"{BASE}/market")
        out = parse_indices(r.text)
        if not out:
            self.snapshot("market", r.text)
            raise ScrapeError("no index cards found on /market")
        return out

    def issues(self, issue_type: int, length: int = 20) -> list[dict]:
        r = self.get(
            f"{BASE}/existing-issues",
            params={"type": issue_type, "draw": 1, "start": 0, "length": length},
            headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        )
        try:
            payload = r.json()
        except ValueError as e:
            self.snapshot(f"issues-{issue_type}", r.text)
            raise ScrapeError(f"existing-issues type={issue_type} did not return JSON") from e
        return parse_issues_json(payload, issue_type)

    def all_issues(self) -> list[dict]:
        out: list[dict] = []
        for t in ISSUE_TYPES:
            out.extend(self.issues(t))
        return out

    def news(self, limit: int = 20) -> list[dict]:
        r = self.get(f"{BASE}/category/latest")
        items = parse_news_list(r.text)[:limit]
        if not items:
            self.snapshot("news-list", r.text)
            raise ScrapeError("no news items parsed from /category/latest")
        return items

    def news_body(self, url: str) -> str:
        return parse_news_body(self.get(url).text)
