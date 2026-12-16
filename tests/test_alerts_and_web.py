import datetime as dt

from fastapi.testclient import TestClient

from app.alerts import rules
from app.alerts.emailer import send_once
from app.db.models import DailyPrice, Security, Transaction, WatchItem
from app.ingest import upsert_event, upsert_news, upsert_prices


def _issue(uid="u1", status="upcoming", **kw):
    d = {"uid": uid, "type": "IPO", "symbol": "NEWCO", "company": "New Co Ltd", "title": "IPO: New Co",
         "open_date": dt.date(2026, 12, 20), "close_date": dt.date(2026, 12, 24), "units": 1e6, "price": 100.0,
         "status": status, "source": "sharesansar", "source_url": "https://example.test"}
    d.update(kw)
    return d


def test_dedupe(db, outbox):
    assert send_once(db, "k1", "t", "Subject", "<p>x</p>") is True
    assert send_once(db, "k1", "t", "Subject", "<p>x</p>") is False
    assert len(outbox) == 1


def test_issue_lifecycle_alerts(db, outbox):
    ch = upsert_event(db, _issue(status="coming_soon", open_date=None, close_date=None))
    assert ch.is_new
    assert rules.issue_alerts(db, [ch]) is False  # coming soon: no email yet
    ch = upsert_event(db, _issue(status="upcoming"))
    assert not ch.is_new and "status" in ch.changed
    assert rules.issue_alerts(db, [ch]) is True
    ch = upsert_event(db, _issue(status="open"))
    assert rules.issue_alerts(db, [ch]) is True
    assert "Now open" in outbox[-1][0]
    ch = upsert_event(db, _issue(status="open"))  # re-scrape, nothing changed
    assert rules.issue_alerts(db, [ch]) is False
    assert len(outbox) == 2
    assert rules.closing_soon_alerts(db, dt.date(2026, 12, 23)) is True
    assert rules.closing_soon_alerts(db, dt.date(2026, 12, 23)) is False


def test_bonus_alert_for_holder(db, outbox):
    db.add(Transaction(date=dt.date(2026, 1, 1), symbol="SMH", type="BUY", quantity=200, price=300))
    db.commit()
    ch = upsert_event(db, {"uid": "a1", "type": "BONUS", "symbol": "SMH", "title": "14% Bonus share approved (SMH)",
                           "bonus_pct": 14.0, "source": "merolagani", "source_url": "https://example.test/a"})
    assert rules.corporate_action_alerts(db, [ch]) is True
    subject, html = outbox[-1]
    assert "SMH" in subject and "you hold 200" in subject
    assert "28" in html  # entitlement 14% of 200


def test_agm_for_unrelated_company_is_quiet(db, outbox):
    ch = upsert_event(db, {"uid": "a2", "type": "AGM", "symbol": "ZZZ", "title": "ZZZ AGM", "source": "merolagani"})
    assert rules.corporate_action_alerts(db, [ch]) is False


def test_news_upsert_dedupes(db):
    items = [{"url": "https://n/1", "title": "A", "source": "s"}, {"url": "https://n/1", "title": "A", "source": "s"}]
    assert len(upsert_news(db, items)) == 1
    db.commit()
    assert len(upsert_news(db, items)) == 0


def test_web_pages_render(db):
    from app.web.main import app

    db.add(Security(symbol="ABC", name="Abc Bank Limited"))
    day = dt.date(2026, 1, 1)
    for i in range(80):
        upsert_prices(db, day + dt.timedelta(days=i), [{"symbol": "ABC", "open": 100 + i, "high": 101 + i, "low": 99 + i,
                                                       "close": 100 + i, "volume": 1000, "turnover": 2e6, "prev_close": 99 + i}])
    db.add(WatchItem(symbol="ABC", target_price=500))
    db.add(Transaction(date=day, symbol="ABC", type="BUY", quantity=10, price=100))
    db.commit()
    c = TestClient(app)
    for path in ["/", "/signals", "/portfolio", "/watchlist", "/events", "/news", "/health", "/stock/ABC", "/search?q=AB"]:
        r = c.get(path)
        assert r.status_code == 200, (path, r.text[:500])
    assert c.get("/api/prices/ABC").json()["candles"][0]["time"] == "2026-01-01"
    r = c.post("/portfolio/txn", data={"date": "2026-02-01", "symbol": "abc", "type": "SELL", "quantity": 5, "price": 150},
               follow_redirects=False)
    assert r.status_code == 303
    page = c.get("/portfolio").text
    assert "Realized trades" in page
    assert c.get("/stock/NOPE").status_code == 404
