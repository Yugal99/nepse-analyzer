"""Parsers run against real pages saved from the sources (tests/fixtures)."""
import datetime as dt
import json

from app.scrapers import merolagani as ml
from app.scrapers import sharesansar as ss
from app.scrapers.base import parse_date, parse_num
from app.scrapers.news_portals import parse_feed


def test_parse_helpers():
    assert parse_num("1,234.50") == 1234.5
    assert parse_num("-0.60") == -0.6
    assert parse_num("") is None and parse_num("-") is None
    assert parse_date("Dec 15, 2026") == dt.date(2026, 12, 15)
    assert parse_date("Tuesday, December 15, 2026") == dt.date(2026, 12, 15)
    assert parse_date("2026-12-04") == dt.date(2026, 12, 4)


def test_price_table(fixture_text):
    as_of, rows, names = ss.parse_price_table(fixture_text("ss_today_price.html"))
    assert as_of == dt.date(2026, 12, 15)
    assert len(rows) > 250
    r = next(x for x in rows if x["symbol"] == "ACLBSL")
    assert r["close"] == 728.0 and r["open"] == 735.0 and r["turnover"] == 553807.0 and r["trades"] == 19
    assert names["ADBL"] == "Agricultural Development Bank Limited"


def test_indices(fixture_text):
    idx = ss.parse_indices(fixture_text("ss_market.html"))
    nepse = next(i for i in idx if i["name"] == "NEPSE Index")
    assert nepse["value"] == 2574.71 and nepse["change_pct"] == -0.09
    assert len({i["name"] for i in idx}) == len(idx)


def test_issues(fixture_text):
    ev = ss.parse_issues_json(json.loads(fixture_text("ss_issues_ipo.json")), 1)
    hphl = next(e for e in ev if e["symbol"] == "HPHL")
    assert hphl["type"] == "IPO" and hphl["units"] == 3464500 and hphl["price"] == 100
    assert hphl["open_date"] == dt.date(2026, 12, 4) and hphl["status"] == "closed"
    assert "<a" not in hphl["company"]
    rights = ss.parse_issues_json(json.loads(fixture_text("ss_issues_right.json")), 3)
    assert rights and all(e["type"] == "RIGHT" for e in rights)


def test_news(fixture_text):
    items = ss.parse_news_list(fixture_text("ss_news_list.html"))
    assert len(items) >= 10
    assert items[0]["url"].startswith("https://www.sharesansar.com/newsdetail/")
    assert items[0]["published_at"] == dt.date(2026, 12, 15)
    body = ss.parse_news_body(fixture_text("ss_news_detail.html"))
    assert "ICRA Nepal" in body


def test_announcements(fixture_text):
    _, _, names = ss.parse_price_table(fixture_text("ss_today_price.html"))
    items = ml.parse_announcements(fixture_text("ml_announcements.html"), {v: k for k, v in names.items()})
    assert len(items) == 50
    smh = items[0]
    assert smh["type"] == "BONUS" and smh["symbol"] == "SMH"
    assert smh["bonus_pct"] == 14.0 and smh["cash_pct"] == 4.421
    shpc = items[1]
    assert shpc["type"] == "BOOK_CLOSE" and shpc["bonus_pct"] == 10.0 and shpc["symbol"] == "SHPC"
    assert sum(1 for i in items if i["symbol"]) >= 25  # name matching resolves most


def test_classifier():
    c = ml.classify_announcement
    assert c("XYZ Bank proposes 12% bonus share and 0.63% cash dividend")["type"] == "BONUS"
    assert c("Information regarding 4th AGM and a Book Closure Date - Foo (FOO)")["type"] == "BOOK_CLOSE"
    assert c("Foo Ltd is going to issue 1:1 ratio right shares")["type"] == "RIGHT"
    assert c("Foo has notified that its 6th AGM is scheduled")["type"] == "AGM"
    assert c("Foo has published a notice regarding new interest rate")["type"] == "OTHER"


def test_rss():
    xml = """<?xml version="1.0"?><rss><channel>
      <item><title>Hello</title><link>https://x.test/a</link><pubDate>Tue, 15 Dec 2026 10:00:00 +0545</pubDate>
      <description>&lt;p&gt;Body&lt;/p&gt;</description></item></channel></rss>"""
    items = parse_feed(xml, "x.test")
    assert items[0]["url"] == "https://x.test/a" and items[0]["published_at"] == dt.date(2026, 12, 15)
    assert items[0]["body"] == "Body"
