"""Generic RSS/Atom reader for extra business-news portals.

Add feeds via the NEWS_RSS_FEEDS env var (comma-separated URLs). Example:
    NEWS_RSS_FEEDS=https://example-business-portal.com/feed
Any WordPress site usually exposes /feed. Items flow through the same sentiment pipeline.
"""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

from app.scrapers.base import BaseScraper, parse_date

_ATOM = "{http://www.w3.org/2005/Atom}"


def parse_feed(xml_text: str, source: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter("item"):  # RSS 2.0
        link = (it.findtext("link") or "").strip()
        if not link:
            continue
        pub = it.findtext("pubDate")
        try:
            published = parsedate_to_datetime(pub).date() if pub else None
        except (TypeError, ValueError):
            published = None
        desc = re.sub(r"<[^>]+>", "", it.findtext("description") or "").strip()
        items.append(
            {
                "url": link,
                "title": (it.findtext("title") or "").strip(),
                "published_at": published,
                "body": desc or None,
                "source": source,
            }
        )
    for entry in root.iter(f"{_ATOM}entry"):  # Atom
        link_el = entry.find(f"{_ATOM}link")
        link = link_el.get("href") if link_el is not None else ""
        if not link:
            continue
        items.append(
            {
                "url": link,
                "title": (entry.findtext(f"{_ATOM}title") or "").strip(),
                "published_at": parse_date((entry.findtext(f"{_ATOM}updated") or "")[:10]),
                "body": re.sub(r"<[^>]+>", "", entry.findtext(f"{_ATOM}summary") or "").strip() or None,
                "source": source,
            }
        )
    return items


class RssNews(BaseScraper):
    name = "rss"

    def feeds(self) -> list[str]:
        raw = os.environ.get("NEWS_RSS_FEEDS", "")
        return [u.strip() for u in raw.split(",") if u.strip()]

    def fetch_all(self) -> list[dict]:
        out = []
        for url in self.feeds():
            r = self.get(url)
            out.extend(parse_feed(r.text, source=urlparse(url).netloc))
        return out
