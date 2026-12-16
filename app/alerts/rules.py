"""What triggers an email. Each rule builds one (batched) email and is idempotent via alert keys."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.alerts.emailer import render, send_once
from app.config import get_settings
from app.db.models import CorporateEvent, DailyPrice, EventType, News, Signal, Transaction, WatchItem
from app.ingest import EventChange, consecutive_failures
from app.portfolio import service as pf

ISSUE_TYPES = {
    EventType.IPO.value, EventType.FPO.value, EventType.RIGHT.value, EventType.IPO_LOCAL.value,
    EventType.IPO_MIGRANT.value, EventType.MUTUAL_FUND.value, EventType.DEBENTURE.value,
}
CORP_ACTION_TYPES = {
    EventType.BONUS.value, EventType.CASH_DIVIDEND.value, EventType.BOOK_CLOSE.value,
    EventType.AGM.value, EventType.RIGHT.value, EventType.AUCTION.value,
}


def holdings(s: Session) -> dict[str, float]:
    positions, _ = pf.build(s.scalars(select(Transaction)).all())
    return {sym: p.quantity for sym, p in positions.items() if p.quantity > 0}


def interest_symbols(s: Session) -> tuple[dict[str, float], set[str]]:
    held = holdings(s)
    watch = set(s.scalars(select(WatchItem.symbol)))
    return held, watch | set(held)


def _event_view(e: CorporateEvent, held: dict[str, float]) -> SimpleNamespace:
    v = SimpleNamespace(**{c: getattr(e, c) for c in (
        "type", "symbol", "title", "open_date", "close_date", "status", "issue_manager",
        "bonus_pct", "cash_pct", "source_url", "uid")})
    v.held = held.get(e.symbol or "", 0)
    v.entitlement = pf.bonus_entitlement(v.held, e.bonus_pct) if v.held and e.bonus_pct else None
    return v


# -- IPO / FPO / right-share issues ------------------------------------------------------------
def issue_alerts(s: Session, changes: list[EventChange]) -> bool:
    """New issues announced, or an issue that just opened."""
    held, _ = interest_symbols(s)
    keys, views = [], []
    for ch in changes:
        e = ch.event
        if e.type not in ISSUE_TYPES:
            continue
        if e.type == EventType.RIGHT.value and e.symbol not in held and not get_settings().alert_ipo_for_all:
            continue
        if e.status in ("open", "upcoming") and (ch.is_new or "status" in ch.changed or "open_date" in ch.changed):
            keys.append(f"issue:{e.uid}:{e.status}:{e.open_date}")
            views.append(_event_view(e, held))
    if not views:
        return False
    opened = [v for v in views if v.status == "open"]
    subject = (
        f"🟢 Now open: {', '.join(v.symbol or v.title[:30] for v in opened[:3])}" if opened
        else f"New issue announced: {', '.join(v.symbol or v.title[:30] for v in views[:3])}"
    )
    html = render("events.html", heading="Share issues", events=views,
                  intro="Apply through MeroShare (ASBA) before the closing date.")
    return send_once(s, keys, "issue", subject, html)


def closing_soon_alerts(s: Session, today: dt.date) -> bool:
    """Reminder the day before (and morning of) an issue's closing date."""
    held, _ = interest_symbols(s)
    q = select(CorporateEvent).where(
        CorporateEvent.type.in_(ISSUE_TYPES),
        CorporateEvent.close_date.in_([today, today + dt.timedelta(days=1)]),
        CorporateEvent.status.in_(["open", "upcoming"]),
    )
    events = s.scalars(q).all()
    if not events:
        return False
    keys = [f"closing:{e.uid}:{e.close_date}" for e in events]
    views = [_event_view(e, held) for e in events]
    html = render("events.html", heading="Closing soon", events=views,
                  intro="These issues close today or tomorrow. Applications usually close at 5 PM.")
    return send_once(s, keys, "closing", f"⏰ Closing soon: {', '.join(v.symbol or '?' for v in views[:4])}", html)


# -- Bonus / dividend / book closure / AGM ----------------------------------------------------
def corporate_action_alerts(s: Session, changes: list[EventChange]) -> bool:
    held, interest = interest_symbols(s)
    cfg = get_settings()

    def wanted(e: CorporateEvent) -> bool:
        if cfg.alert_events_for_all_companies or e.symbol in interest:
            return True
        # Bonus/dividend declarations are useful market-wide (dividend plays before book closure)
        return cfg.alert_bonus_for_all and e.type in (EventType.BONUS.value, EventType.CASH_DIVIDEND.value)

    picked = [
        ch.event for ch in changes
        if ch.is_new and ch.event.type in CORP_ACTION_TYPES and ch.event.source == "merolagani"
        and wanted(ch.event)
    ]
    if not picked:
        return False
    views = sorted((_event_view(e, held) for e in picked), key=lambda v: (not v.held, v.type))
    mine = [v for v in views if v.held]
    subject = (
        f"📢 {mine[0].type.replace('_', ' ').title()} — {mine[0].symbol} (you hold {mine[0].held:,.0f})"
        if mine else f"📢 {len(views)} new announcement(s): {', '.join(v.symbol or '?' for v in views[:4])}"
    )
    html = render("events.html", heading="Corporate actions", events=views,
                  footer="Book-closure dates in announcements are usually in Bikram Sambat — check the source.")
    return send_once(s, [f"corp:{e.uid}" for e in picked], "corporate", subject, html)


# -- Signals ------------------------------------------------------------------------------------
def signal_alerts(s: Session, day: dt.date) -> bool:
    held, interest = interest_symbols(s)
    if not interest:
        return False
    sigs = s.scalars(
        select(Signal).where(Signal.date == day, Signal.symbol.in_(interest), Signal.action != "HOLD")
    ).all()
    watch = {w.symbol: w for w in s.scalars(select(WatchItem))}
    views = []
    for g in sigs:
        if g.action == "BUY" and g.symbol in held:
            note = "add to position?"
        elif g.action == "SELL" and g.symbol not in held:
            continue  # nothing to sell
        else:
            note = ""
        views.append(SimpleNamespace(symbol=g.symbol, action=g.action, score=g.score, close=g.close,
                                     stop_loss=g.stop_loss, target=g.target, reasons=g.reasons,
                                     held=held.get(g.symbol), note=note))
    # Watchlist price triggers
    closes = {p.symbol: p.close for p in s.scalars(select(DailyPrice).where(DailyPrice.date == day))}
    for sym, w in watch.items():
        c = closes.get(sym)
        if c is None:
            continue
        if w.target_price and c >= w.target_price:
            views.append(SimpleNamespace(symbol=sym, action="TARGET HIT", score=0, close=c, stop_loss=None,
                                         target=w.target_price, reasons=[f"Close {c} ≥ your target {w.target_price}"],
                                         held=held.get(sym), note=""))
        if w.stop_price and c <= w.stop_price:
            views.append(SimpleNamespace(symbol=sym, action="STOP HIT", score=0, close=c, stop_loss=w.stop_price,
                                         target=None, reasons=[f"Close {c} ≤ your stop {w.stop_price}"],
                                         held=held.get(sym), note=""))
    if not views:
        return False
    keys = [f"signal:{v.symbol}:{day}:{v.action}" for v in views]
    subject = "📈 Signals: " + ", ".join(f"{v.action} {v.symbol}" for v in views[:4])
    html = render("signals.html", heading=f"Signals for {day}", signals=views,
                  intro="Signals for your holdings and watchlist (end-of-day data).")
    return send_once(s, keys, "signal", subject, html)


# -- News ---------------------------------------------------------------------------------------
def news_alerts(s: Session, analysed: list[News]) -> bool:
    _, interest = interest_symbols(s)
    hot = [
        n for n in analysed
        if (n.impact or 0) >= 0.6 and abs(n.sentiment or 0) >= 0.4 and set(n.symbols or []) & interest
    ]
    if not hot:
        return False
    html = render("news.html", heading="Important news for your stocks", items=hot)
    subject = "📰 " + hot[0].title[:80] + (f" (+{len(hot) - 1} more)" if len(hot) > 1 else "")
    return send_once(s, [f"news:{n.url}" for n in hot], "news", subject, html)


# -- Market & health ------------------------------------------------------------------------------
def index_move_alert(s: Session, day: dt.date, indices: list[dict]) -> bool:
    th = get_settings().index_move_alert_pct
    nepse = next((i for i in indices if i["name"].upper().startswith("NEPSE")), None)
    if not nepse or nepse.get("change_pct") is None or abs(nepse["change_pct"]) < th:
        return False
    direction = "up" if nepse["change_pct"] > 0 else "down"
    html = render("simple.html", heading="Big market move", lines=[
        f"NEPSE is {direction} {nepse['change_pct']:+.2f}% at {nepse['value']:,.2f} today.",
        "Circuit breakers trigger at ±4% (15 min halt), ±5% (40 min) and ±6% (rest of day).",
    ])
    return send_once(s, f"index:{day}:{direction}", "index",
                     f"{'🚀' if direction == 'up' else '🔻'} NEPSE {nepse['change_pct']:+.2f}%", html)


def scraper_health_alert(s: Session, source: str, error: str, today: dt.date) -> bool:
    n = consecutive_failures(s, source)
    if n < get_settings().scraper_failure_alert_after:
        return False
    html = render("simple.html", heading="Scraper failing", lines=[
        f"Source '{source}' has failed {n} runs in a row. Data from it is stale until fixed.",
        "Likely the site changed its layout or is blocking requests. Raw snapshots are in data/snapshots/.",
    ], pre=error[-2000:])
    return send_once(s, f"scraper-down:{source}:{today}", "health", f"⚠️ Scraper '{source}' is failing", html)
