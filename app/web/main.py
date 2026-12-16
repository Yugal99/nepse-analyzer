"""Dashboard: FastAPI + server-rendered Jinja templates (+ HTMX, lightweight-charts via CDN)."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote_plus

import pandas as pd
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.alerts.rules import ISSUE_TYPES
from app.analysis import backtest, signals
from app.config import get_settings
from app.db.models import (
    CashDividend, CorporateEvent, DailyPrice, IndexValue, News, ScraperRun, Security, Signal,
    Transaction, WatchItem,
)
from app.db.session import SessionLocal, init_db
from app.jobs import market_up_series, sentiment_series
from app.portfolio import importers
from app.portfolio import service as pf

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="NEPSE Analyzer", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["money"] = lambda v: "—" if v is None else f"{v:,.2f}"
templates.env.filters["num"] = lambda v, d=2: "—" if v is None else f"{v:,.{d}f}"
templates.env.filters["pct"] = lambda v: "—" if v is None else f"{v:+.2f}%"
templates.env.globals["site_title"] = get_settings().web_title


def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def redirect(path: str, msg: str = "") -> RedirectResponse:
    return RedirectResponse(f"{path}?msg={quote_plus(msg)}" if msg else path, status_code=303)


def last_date(s: Session) -> dt.date | None:
    return s.scalar(select(func.max(DailyPrice.date)))


def ltp_map(s: Session) -> dict[str, float]:
    """Latest close per symbol (a scrip that didn't trade on the last day keeps its last close)."""
    sub = select(DailyPrice.symbol, func.max(DailyPrice.date).label("d")).group_by(DailyPrice.symbol).subquery()
    rows = s.execute(
        select(DailyPrice.symbol, DailyPrice.close)
        .join(sub, (DailyPrice.symbol == sub.c.symbol) & (DailyPrice.date == sub.c.d))
    ).all()
    return dict(rows)


def portfolio_state(s: Session):
    txns = s.scalars(select(Transaction).order_by(Transaction.date)).all()
    divs: dict[str, float] = defaultdict(float)
    for d in s.scalars(select(CashDividend)):
        divs[d.symbol] += d.amount
    positions, realized = pf.build(txns, ltp_map(s), divs)
    return txns, positions, realized


def bonus_suggestions(s: Session, txns, positions) -> list[dict]:
    """'Price adjusted for X% bonus' announcements for scrips you held on book-closure day."""
    held = {sym for sym, p in positions.items() if p.quantity > 0}
    if not held:
        return []
    evs = s.scalars(
        select(CorporateEvent).where(
            CorporateEvent.type == "BOOK_CLOSE", CorporateEvent.bonus_pct.is_not(None),
            CorporateEvent.applied_to_portfolio == False, CorporateEvent.symbol.in_(held),  # noqa: E712
        )
    ).all()
    out = []
    for e in evs:
        on = (e.announced_on or dt.date.today()) - dt.timedelta(days=1)
        qty = pf.quantity_on(txns, e.symbol, on)
        ent = pf.bonus_entitlement(qty, e.bonus_pct)
        if ent > 0:
            out.append({"event": e, "qty": qty, "entitlement": ent})
    return out


def signal_map(s: Session) -> dict[str, Signal]:
    day = last_date(s)
    return {g.symbol: g for g in s.scalars(select(Signal).where(Signal.date == day))} if day else {}


# -- Pages ------------------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, s: Session = Depends(db)):
    day = last_date(s)
    idx_day = s.scalar(select(func.max(IndexValue.date)))
    indices = s.scalars(select(IndexValue).where(IndexValue.date == idx_day).order_by(IndexValue.id)).all() if idx_day else []
    sigs = s.scalars(select(Signal).where(Signal.date == day)).all() if day else []
    buys = sorted([g for g in sigs if g.action == "BUY"], key=lambda g: -g.score)[:10]
    sells = sorted([g for g in sigs if g.action == "SELL"], key=lambda g: g.score)[:10]
    issues = s.scalars(
        select(CorporateEvent).where(CorporateEvent.type.in_(ISSUE_TYPES), CorporateEvent.status.in_(["open", "upcoming"]))
        .order_by(CorporateEvent.open_date)
    ).all()
    news = s.scalars(select(News).order_by(News.id.desc()).limit(8)).all()
    txns, positions, realized = portfolio_state(s)
    breadth = None
    if day:
        rows = s.execute(select(DailyPrice.close, DailyPrice.prev_close).where(DailyPrice.date == day)).all()
        breadth = {
            "advances": sum(1 for c, p in rows if p and c > p),
            "declines": sum(1 for c, p in rows if p and c < p),
            "unchanged": sum(1 for c, p in rows if p and c == p),
        }
    return templates.TemplateResponse(request, "dashboard.html", {
        "day": day, "indices": indices[:8], "buys": buys, "sells": sells, "issues": issues, "news": news,
        "summary": pf.summary(positions, realized), "breadth": breadth, "signal_count": len(sigs),
        "suggestions": bonus_suggestions(s, txns, positions),
    })


@app.get("/stock/{symbol}", response_class=HTMLResponse)
def stock(request: Request, symbol: str, s: Session = Depends(db)):
    symbol = symbol.upper()
    sec = s.get(Security, symbol)
    if not sec:
        raise HTTPException(404, f"Unknown symbol {symbol}")
    cfg = get_settings()
    rows = s.execute(
        select(DailyPrice.date, DailyPrice.open, DailyPrice.high, DailyPrice.low, DailyPrice.close,
               DailyPrice.volume, DailyPrice.turnover).where(DailyPrice.symbol == symbol).order_by(DailyPrice.date)
    ).all()
    sig = s.scalar(select(Signal).where(Signal.symbol == symbol).order_by(Signal.date.desc()).limit(1))
    bt_summary, edge, trades = None, [], []
    if len(rows) >= 60:
        g = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume", "turnover"])
        g["date"] = pd.to_datetime(g["date"])
        g = g.set_index("date")
        allp = pd.DataFrame(
            s.execute(select(DailyPrice.symbol, DailyPrice.date, DailyPrice.close)
                      .where(DailyPrice.date >= g.index.min().date())).all(),
            columns=["symbol", "date", "close"],
        )
        allp["date"] = pd.to_datetime(allp["date"])
        se = sentiment_series(s, g.index.min().date()).get(symbol)
        scored = signals.score_frame(
            g, market_up_series(s, allp), se.reindex(g.index, method="ffill") if se is not None else None
        )
        tr = backtest.run(scored, cfg.buy_threshold, cfg.sell_threshold)
        bt_summary = backtest.summarize(tr)
        trades = tr[-10:][::-1]
        edge = backtest.component_edge(scored).to_dict("records")
    recent = s.scalars(select(News).order_by(News.id.desc()).limit(400)).all()
    news = [n for n in recent if symbol in (n.symbols or [])][:10]
    events = s.scalars(select(CorporateEvent).where(CorporateEvent.symbol == symbol)
                       .order_by(CorporateEvent.id.desc()).limit(15)).all()
    _, positions, _ = portfolio_state(s)
    pos = positions.get(symbol)
    return templates.TemplateResponse(request, "stock.html", {
        "sec": sec, "sig": sig, "bt": bt_summary, "trades": trades, "edge": edge, "news": news,
        "events": events, "pos": pos if pos and pos.quantity > 0 else None, "watch": s.get(WatchItem, symbol),
        "last": rows[-1] if rows else None, "buy_th": cfg.buy_threshold, "sell_th": cfg.sell_threshold,
    })


@app.get("/api/prices/{symbol}")
def api_prices(symbol: str, s: Session = Depends(db)):
    rows = s.execute(
        select(DailyPrice.date, DailyPrice.open, DailyPrice.high, DailyPrice.low, DailyPrice.close, DailyPrice.volume)
        .where(DailyPrice.symbol == symbol.upper()).order_by(DailyPrice.date)
    ).all()
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    if df.empty:
        return JSONResponse({"candles": [], "sma50": [], "sma200": [], "volume": []})
    for c in ("open", "high", "low"):
        df[c] = df[c].fillna(df["close"])
    df["sma50"] = df["close"].rolling(50).mean()
    df["sma200"] = df["close"].rolling(200).mean()
    t = df["date"].astype(str)
    return {
        "candles": [{"time": d, "open": o, "high": h, "low": lo, "close": c}
                    for d, o, h, lo, c in zip(t, df["open"], df["high"], df["low"], df["close"])],
        "volume": [{"time": d, "value": 0 if pd.isna(v) else v} for d, v in zip(t, df["volume"])],
        "sma50": [{"time": d, "value": v} for d, v in zip(t, df["sma50"]) if pd.notna(v)],
        "sma200": [{"time": d, "value": v} for d, v in zip(t, df["sma200"]) if pd.notna(v)],
    }


@app.get("/signals", response_class=HTMLResponse)
def signals_page(request: Request, action: str = "BUY", s: Session = Depends(db)):
    day = last_date(s)
    sigs = []
    if day:
        q = select(Signal).where(Signal.date == day)
        if action in ("BUY", "SELL", "HOLD"):
            q = q.where(Signal.action == action)
        sigs = sorted(s.scalars(q).all(), key=lambda g: g.score if action == "SELL" else -g.score)
    return templates.TemplateResponse(request, "signals.html", {"sigs": sigs, "day": day, "action": action})


@app.get("/events", response_class=HTMLResponse)
def events_page(request: Request, s: Session = Depends(db)):
    issues = s.scalars(select(CorporateEvent).where(CorporateEvent.type.in_(ISSUE_TYPES), CorporateEvent.source == "sharesansar")
                       .order_by(CorporateEvent.open_date.desc().nulls_first()).limit(80)).all()
    anns = s.scalars(select(CorporateEvent).where(CorporateEvent.source == "merolagani")
                     .order_by(CorporateEvent.announced_on.desc(), CorporateEvent.id.desc()).limit(150)).all()
    return templates.TemplateResponse(request, "events.html", {"issues": issues, "anns": anns})


@app.get("/news", response_class=HTMLResponse)
def news_page(request: Request, s: Session = Depends(db)):
    items = s.scalars(select(News).order_by(News.published_at.desc(), News.id.desc()).limit(150)).all()
    return templates.TemplateResponse(request, "news.html", {"items": items})


@app.get("/health", response_class=HTMLResponse)
def health_page(request: Request, s: Session = Depends(db)):
    rows = []
    for src in sorted(s.scalars(select(ScraperRun.source).distinct()).all()):
        runs = s.scalars(select(ScraperRun).where(ScraperRun.source == src).order_by(ScraperRun.id.desc()).limit(10)).all()
        last_ok = s.scalar(select(func.max(ScraperRun.started_at)).where(ScraperRun.source == src, ScraperRun.ok == True))  # noqa: E712
        rows.append({"source": src, "runs": runs, "last_ok": last_ok})
    return templates.TemplateResponse(request, "health.html", {"rows": rows, "last_price_date": last_date(s)})


@app.get("/healthz")
def healthz():
    return {"ok": True}


# -- Portfolio --------------------------------------------------------------------------------
@app.get("/portfolio", response_class=HTMLResponse)
def portfolio_page(request: Request, msg: str = "", s: Session = Depends(db)):
    txns, positions, realized = portfolio_state(s)
    secs = {x.symbol: x for x in s.scalars(select(Security))}
    held = sorted((p for p in positions.values() if p.quantity > 0), key=lambda p: -(p.market_value or 0))
    by_sector: dict[str, float] = defaultdict(float)
    for p in held:
        sec = secs.get(p.symbol)
        by_sector[(sec.sector if sec else None) or "Unclassified"] += p.market_value or p.total_cost
    return templates.TemplateResponse(request, "portfolio.html", {
        "held": held, "realized": realized[::-1], "summary": pf.summary(positions, realized), "txns": txns[::-1],
        "sig_map": signal_map(s), "by_sector": sorted(by_sector.items(), key=lambda kv: -kv[1]), "msg": msg,
        "suggestions": bonus_suggestions(s, txns, positions), "today": dt.date.today(),
        "dividends": s.scalars(select(CashDividend).order_by(CashDividend.date.desc())).all(),
        "needs_price": [t for t in txns if t.type in ("BUY", "SELL") and not t.price],
        "types": sorted(importers.VALID_TYPES),
    })


@app.post("/portfolio/txn")
def add_txn(
    date: dt.date = Form(...), symbol: str = Form(...), type: str = Form(...), quantity: float = Form(...),
    price: float = Form(0.0), note: str = Form(""), s: Session = Depends(db),
):
    if type not in importers.VALID_TYPES or quantity <= 0:
        raise HTTPException(400, "bad type or quantity")
    s.add(Transaction(date=date, symbol=symbol.strip().upper(), type=type, quantity=quantity, price=price, note=note or None))
    s.commit()
    return redirect("/portfolio", "Transaction added")


@app.post("/portfolio/txn/{txn_id}/price")
def set_price(txn_id: int, price: float = Form(...), s: Session = Depends(db)):
    t = s.get(Transaction, txn_id)
    if t:
        t.price = price
        if t.note and t.note.startswith(importers.NEEDS_PRICE):
            t.note = t.note.split(" · ", 1)[-1]
        s.commit()
    return redirect("/portfolio", "Price updated")


@app.post("/portfolio/txn/{txn_id}/delete")
def delete_txn(txn_id: int, s: Session = Depends(db)):
    t = s.get(Transaction, txn_id)
    if t:
        s.delete(t)
        s.commit()
    return redirect("/portfolio", "Transaction deleted")


@app.post("/portfolio/import")
async def import_csv(file: UploadFile = File(...), s: Session = Depends(db)):
    text = (await file.read()).decode("utf-8", errors="replace")
    rows, warnings = importers.parse_csv(text)
    for r in rows:
        s.add(Transaction(**r))
    s.commit()
    return redirect("/portfolio", f"Imported {len(rows)} transactions. " + " ".join(warnings[:5]))


@app.post("/portfolio/bonus/{event_id}")
def apply_bonus(event_id: int, action: str = Form("apply"), s: Session = Depends(db)):
    e = s.get(CorporateEvent, event_id)
    if not e:
        raise HTTPException(404)
    if action == "apply" and not e.applied_to_portfolio:
        txns = s.scalars(select(Transaction)).all()
        on = (e.announced_on or dt.date.today()) - dt.timedelta(days=1)
        ent = pf.bonus_entitlement(pf.quantity_on(txns, e.symbol, on), e.bonus_pct or 0)
        if ent > 0:
            s.add(Transaction(date=e.announced_on or dt.date.today(), symbol=e.symbol, type="BONUS",
                              quantity=ent, price=pf.FACE_VALUE, note=f"{e.bonus_pct:g}% bonus (auto)", event_id=e.id))
    e.applied_to_portfolio = True
    s.commit()
    return redirect("/portfolio", "Bonus applied" if action == "apply" else "Bonus suggestion dismissed")


@app.post("/portfolio/dividend")
def add_dividend(date: dt.date = Form(...), symbol: str = Form(...), amount: float = Form(...),
                 note: str = Form(""), s: Session = Depends(db)):
    s.add(CashDividend(date=date, symbol=symbol.strip().upper(), amount=amount, note=note or None))
    s.commit()
    return redirect("/portfolio", "Dividend recorded")


# -- Watchlist --------------------------------------------------------------------------------
@app.get("/watchlist", response_class=HTMLResponse)
def watchlist_page(request: Request, s: Session = Depends(db)):
    items = s.scalars(select(WatchItem).order_by(WatchItem.symbol)).all()
    return templates.TemplateResponse(request, "watchlist.html", {"items": items, "ltp": ltp_map(s), "sig_map": signal_map(s)})


@app.post("/watchlist")
def add_watch(symbol: str = Form(...), target_price: str = Form(""), stop_price: str = Form(""),
              note: str = Form(""), s: Session = Depends(db)):
    sym = symbol.strip().upper()
    w = s.get(WatchItem, sym) or WatchItem(symbol=sym)
    try:
        w.target_price = float(target_price) if target_price.strip() else None
        w.stop_price = float(stop_price) if stop_price.strip() else None
    except ValueError:
        raise HTTPException(400, "prices must be numbers")
    w.note = note or None
    s.add(w)
    s.commit()
    return redirect("/watchlist")


@app.post("/watchlist/{symbol}/delete")
def del_watch(symbol: str, s: Session = Depends(db)):
    w = s.get(WatchItem, symbol.upper())
    if w:
        s.delete(w)
        s.commit()
    return redirect("/watchlist")


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", s: Session = Depends(db)):
    q = q.strip().upper()
    res = []
    if q:
        res = s.scalars(
            select(Security).where(Security.symbol.like(f"{q}%") | func.upper(Security.name).like(f"%{q}%"))
            .order_by(Security.symbol).limit(10)
        ).all()
    return templates.TemplateResponse(request, "_search.html", {"res": res})
