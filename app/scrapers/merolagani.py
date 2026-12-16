"""MeroLagani: corporate announcements (bonus, dividend, book closure, AGM, right shares)."""
from __future__ import annotations

import html as htmllib
import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.db.models import EventType
from app.scrapers.base import BaseScraper, ScrapeError, parse_date, stable_uid

BASE = "https://merolagani.com"

_PCT = r"(\d+(?:\.\d+)?)\s*%"
_SYMBOL_RE = re.compile(r"\(([A-Z0-9]{2,12})\)\s*$")


def classify_announcement(title: str) -> dict[str, Any]:
    """Turn an announcement headline into a structured event (best-effort, regex based)."""
    t = title.lower()
    out: dict[str, Any] = {"type": EventType.OTHER.value, "bonus_pct": None, "cash_pct": None}

    bonus = re.search(_PCT + r"\s*bonus", t)
    cash = re.search(_PCT + r"\s*cash\s*dividend", t)
    if bonus:
        out["bonus_pct"] = float(bonus.group(1))
    if cash:
        out["cash_pct"] = float(cash.group(1))

    if "price adjusted" in t:
        # Emitted on the book-closure day: bonus/right is now effective for holders.
        out["type"] = EventType.BOOK_CLOSE.value
    elif bonus:
        out["type"] = EventType.BONUS.value
    elif cash or "dividend" in t:
        out["type"] = EventType.CASH_DIVIDEND.value
    elif "book clos" in t:
        out["type"] = EventType.BOOK_CLOSE.value
    elif re.search(r"\bright shares?\b", t):
        out["type"] = EventType.RIGHT.value
    elif re.search(r"\b(agm|sgm)\b|annual general meeting", t):
        out["type"] = EventType.AGM.value
    elif "auction" in t:
        out["type"] = EventType.AUCTION.value
    elif re.search(r"\bipo\b|initial public offering", t):
        out["type"] = EventType.IPO.value
    elif re.search(r"\bfpo\b|further public offering", t):
        out["type"] = EventType.FPO.value

    # AGMs that also fix a book-closure date matter for dividend eligibility
    if out["type"] == EventType.AGM.value and "book clos" in t:
        out["type"] = EventType.BOOK_CLOSE.value
    return out


def resolve_symbol(title: str, name_to_symbol: dict[str, str]) -> str | None:
    """Find the scrip: explicit '(SYM)' suffix first, else the longest company name in the title."""
    m = _SYMBOL_RE.search(title.strip())
    if m:
        return m.group(1)
    tl = title.lower()
    best = None
    for name, sym in name_to_symbol.items():
        n = name.lower()
        if len(n) >= 8 and n in tl and (best is None or len(n) > len(best[0])):
            best = (n, sym)
    return best[1] if best else None


def parse_announcements(html: str, name_to_symbol: dict[str, str] | None = None) -> list[dict[str, Any]]:
    tree = HTMLParser(html)
    container = tree.css_first(".announcement-list")
    if container is None:
        raise ScrapeError(".announcement-list not found")
    out = []
    for media in container.css("div.media"):
        date_el = media.css_first(".pull-left small")
        a = media.css_first(".media-body a")
        if not a:
            continue
        title = htmllib.unescape(a.text(strip=True))
        href = a.attributes.get("href", "")
        url = href if href.startswith("http") else BASE + href
        announced = parse_date(date_el.text(strip=True) if date_el else None)
        cls = classify_announcement(title)
        out.append(
            {
                "uid": stable_uid("ml-ann", url),
                "title": title,
                "announced_on": announced,
                "symbol": resolve_symbol(title, name_to_symbol or {}),
                "source": "merolagani",
                "source_url": url,
                **cls,
            }
        )
    return out


class MeroLagani(BaseScraper):
    name = "merolagani"

    def announcements(self, name_to_symbol: dict[str, str] | None = None) -> list[dict]:
        r = self.get(f"{BASE}/AnnouncementList.aspx")
        try:
            items = parse_announcements(r.text, name_to_symbol)
        except ScrapeError:
            self.snapshot("announcements", r.text)
            raise
        if not items:
            self.snapshot("announcements-empty", r.text)
            raise ScrapeError("no announcements parsed")
        return items
