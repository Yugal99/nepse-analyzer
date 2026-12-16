"""Scheduled jobs + CLI.

    python -m app.jobs --run-once all          # every job once (smoke test)
    python -m app.jobs --run-once prices news  # selected jobs
    python -m app.jobs --schedule              # run forever (worker container)
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
from collections import defaultdict

import pandas as pd
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.alerts import rules
from app.alerts.emailer import render, send_once
from app.analysis import market_breadth, sentiment, signals
from app.config import NPT, get_settings
from app.db.models import CorporateEvent, DailyPrice, IndexValue, News, Security, Signal, Transaction
from app.db.session import init_db, session_scope
from app.ingest import tracked_run, upsert_event, upsert_indices, upsert_news, upsert_prices, upsert_securities
from app.portfolio import service as pf
from app.scrapers.merolagani import MeroLagani
from app.scrapers.news_portals import RssNews
from app.scrapers.sharesansar import ShareSansar

log = logging.getLogger("jobs")

# NEPSE traded Sun–Thu until April 2026, then moved to Mon–Fri. Rather than hard-coding the
# week, treat every day except Saturday as a *possible* session; whether the market actually
# traded is decided by the data (the "as of" date ShareSansar reports).
SATURDAY = 5


def now_npt() -> dt.datetime:
    return dt.datetime.now(NPT)


def is_trading_day(d: dt.date) -> bool:
    """True if the market *may* trade on d (holidays are detected from the data)."""
    return d.weekday() != SATURDAY


def _guard(s: Session, source: str, exc: Exception) -> None:
    log.exception("job %s failed", source)
    try:
        rules.scraper_health_alert(s, source, f"{type(exc).__name__}: {exc}", now_npt().date())
    except Exception:  # never let alerting kill the scheduler
        log.exception("health alert failed")


# -- Jobs -------------------------------------------------------------------------------------
def job_prices() -> None:
    with session_scope() as s:
        try:
            with tracked_run(s, "sharesansar.prices") as run:
                ss = ShareSansar()
                as_of, rows, names = ss.today_prices()
                day = as_of or now_npt().date()
                upsert_securities(s, names)
                run["items"] = upsert_prices(s, day, rows)
            with tracked_run(s, "sharesansar.indices") as run:
                idx = ss.indices()
                run["items"] = upsert_indices(s, day, idx)
            if day == now_npt().date():
                rules.index_move_alert(s, day, idx)
        except Exception as e:
            _guard(s, "sharesansar.prices", e)


def job_issues() -> None:
    with session_scope() as s:
        try:
            with tracked_run(s, "sharesansar.issues") as run:
                items = ShareSansar().all_issues()
                changes = [upsert_event(s, ev) for ev in items]
                s.commit()
                run["items"] = len(items)
            rules.issue_alerts(s, changes)
            rules.closing_soon_alerts(s, now_npt().date())
        except Exception as e:
            _guard(s, "sharesansar.issues", e)


def job_announcements() -> None:
    with session_scope() as s:
        try:
            name_to_symbol = {sec.name: sec.symbol for sec in s.scalars(select(Security)) if sec.name}
            with tracked_run(s, "merolagani.announcements") as run:
                items = MeroLagani().announcements(name_to_symbol)
                changes = [upsert_event(s, ev) for ev in items]
                s.commit()
                run["items"] = len(items)
            rules.corporate_action_alerts(s, changes)
        except Exception as e:
            _guard(s, "merolagani.announcements", e)


def job_news(max_bodies: int = 15, max_analyse: int = 30) -> None:
    with session_scope() as s:
        try:
            ss = ShareSansar()
            with tracked_run(s, "sharesansar.news") as run:
                new = upsert_news(s, ss.news())
                for n in new[:max_bodies]:
                    n.body = ss.news_body(n.url)
                s.commit()
                run["items"] = len(new)
        except Exception as e:
            _guard(s, "sharesansar.news", e)
        rss = RssNews()
        if rss.feeds():
            try:
                with tracked_run(s, "rss.news") as run:
                    run["items"] = len(upsert_news(s, rss.fetch_all()))
            except Exception as e:
                _guard(s, "rss.news", e)

        if not get_settings().anthropic_api_key:
            return
        symbols = sorted(s.scalars(select(Security.symbol)))
        pending = s.scalars(
            select(News).where(News.analyzed == False).order_by(News.id.desc()).limit(max_analyse)  # noqa: E712
        ).all()
        done = []
        for n in pending:
            res = sentiment.analyze_article(n.title, n.body, symbols)
            if res is None:
                continue
            n.sentiment, n.impact, n.summary, n.symbols = res.sentiment, res.impact, res.summary, res.symbols
            n.analyzed = True
            done.append(n)
        s.commit()
        rules.news_alerts(s, done)


def _load_prices(s: Session, since_days: int = 450) -> pd.DataFrame:
    cutoff = now_npt().date() - dt.timedelta(days=since_days)
    rows = s.execute(
        select(DailyPrice.symbol, DailyPrice.date, DailyPrice.open, DailyPrice.high, DailyPrice.low,
               DailyPrice.close, DailyPrice.volume, DailyPrice.turnover).where(DailyPrice.date >= cutoff)
    ).all()
    df = pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume", "turnover"])
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def market_up_series(s: Session, prices: pd.DataFrame) -> pd.Series:
    idx = s.execute(
        select(IndexValue.date, IndexValue.value).where(IndexValue.name == "NEPSE Index").order_by(IndexValue.date)
    ).all()
    if len(idx) >= 60:
        ser = pd.Series([v for _, v in idx], index=pd.to_datetime([d for d, _ in idx]))
    else:  # not enough official index history yet: use breadth proxy from all scrips
        ser = market_breadth.breadth_index(prices)
    return market_breadth.regime(ser)


def sentiment_series(s: Session, since: dt.date) -> dict[str, pd.Series]:
    """Per-symbol impact-weighted news sentiment, carried for 7 calendar days."""
    rows = s.execute(
        select(News.published_at, News.symbols, News.sentiment, News.impact)
        .where(News.analyzed == True, News.published_at >= since)  # noqa: E712
    ).all()
    per: dict[str, dict] = defaultdict(lambda: defaultdict(float))
    for d, syms, sent, imp in rows:
        for sym in syms or []:
            per[sym][pd.Timestamp(d)] += (sent or 0) * (imp or 0)
    out = {}
    for sym, by_day in per.items():
        ser = pd.Series(by_day).sort_index().asfreq("D", fill_value=0.0)
        out[sym] = ser.rolling(7, min_periods=1).sum().clip(-1, 1)
    return out


def job_eod(day: dt.date | None = None) -> None:
    cfg = get_settings()
    with session_scope() as s:
        prices = _load_prices(s)
        if prices.empty:
            log.warning("no price data; run scripts/backfill.py first")
            return
        last = prices["date"].max().date()
        day = day or last
        mkt = market_up_series(s, prices)
        sent = sentiment_series(s, day - dt.timedelta(days=60))
        existing = {g.symbol: g for g in s.scalars(select(Signal).where(Signal.date == day))}
        n = 0
        for sym, g in prices.groupby("symbol"):
            g = g.sort_values("date").set_index("date")
            if g.index[-1].date() != day or len(g) < 60:
                continue
            if g["turnover"].tail(20).mean() < cfg.min_turnover_for_signal:
                continue
            se = sent.get(sym)
            scored = signals.score_frame(g, mkt, se.reindex(g.index, method="ffill") if se is not None else None)
            res = signals.latest_signal(sym, scored, cfg.buy_threshold, cfg.sell_threshold)
            if res is None:
                continue
            row = existing.get(sym) or Signal(symbol=sym, date=day)
            row.score, row.action, row.close = res.score, res.action, res.close
            row.stop_loss, row.target, row.reasons, row.components = res.stop_loss, res.target, res.reasons, res.components
            s.add(row)
            n += 1
        s.commit()
        log.info("EOD: %d signals for %s", n, day)
        rules.signal_alerts(s, day)


def build_digest(s: Session, day: dt.date) -> str:
    today_px = s.execute(
        select(DailyPrice.symbol, DailyPrice.close, DailyPrice.prev_close, DailyPrice.turnover)
        .where(DailyPrice.date == day)
    ).all()
    dfp = pd.DataFrame(today_px, columns=["symbol", "close", "prev_close", "turnover"])
    if not dfp.empty:
        dfp["chg_pct"] = (dfp["close"] / dfp["prev_close"] - 1) * 100
        liquid = dfp[dfp["turnover"] >= 1_000_000]
        gainers = liquid.nlargest(5, "chg_pct").to_dict("records")
        losers = liquid.nsmallest(5, "chg_pct").to_dict("records")
        breadth = market_breadth.advances_declines(dfp)
    else:
        gainers, losers, breadth = [], [], {}
    indices = s.scalars(select(IndexValue).where(IndexValue.date == day).order_by(IndexValue.id)).all()[:5]
    sigs = s.scalars(select(Signal).where(Signal.date == day)).all()
    buys = sorted([g for g in sigs if g.action == "BUY"], key=lambda g: -g.score)[:8]
    sells = sorted([g for g in sigs if g.action == "SELL"], key=lambda g: g.score)[:8]
    sig_by_sym = {g.symbol: g for g in sigs}

    txns = s.scalars(select(Transaction)).all()
    ltp = {r.symbol: r.close for r in today_px}
    positions, realized = pf.build(txns, ltp)
    held = [p for p in positions.values() if p.quantity > 0]
    portfolio = pf.summary(positions, realized) if held else None

    open_issues = s.scalars(
        select(CorporateEvent).where(CorporateEvent.type.in_(rules.ISSUE_TYPES),
                                     CorporateEvent.status.in_(["open", "upcoming"]))
        .order_by(CorporateEvent.open_date)
    ).all()
    news = s.scalars(
        select(News).where(News.published_at >= day - dt.timedelta(days=1), News.analyzed == True)  # noqa: E712
        .order_by(News.impact.desc()).limit(6)
    ).all()
    return render("digest.html", heading=f"Daily digest · {day}", day=day, indices=indices, breadth=breadth,
                  gainers=gainers, losers=losers, buys=buys, sells=sells, held=held, sig_by_sym=sig_by_sym,
                  portfolio=portfolio, open_issues=open_issues, news=news)


def job_digest(day: dt.date | None = None) -> None:
    with session_scope() as s:
        last = s.scalar(select(func.max(DailyPrice.date)))
        day = day or last
        if day is None or day != now_npt().date():
            log.info("digest skipped: no trading data for today")
            return
        send_once(s, f"digest:{day}", "digest", f"📊 NEPSE daily digest — {day}", build_digest(s, day))


def job_weekly() -> None:
    with session_scope() as s:
        day = s.scalar(select(func.max(DailyPrice.date)))
        if day is None:
            return
        wk = now_npt().date().isocalendar()
        send_once(s, f"weekly:{wk.year}-{wk.week}", "weekly", f"🗓️ Weekly NEPSE & portfolio report — {day}",
                  build_digest(s, day))


JOBS = {
    "prices": job_prices,
    "issues": job_issues,
    "announcements": job_announcements,
    "news": job_news,
    "eod": job_eod,
    "digest": job_digest,
    "weekly": job_weekly,
}


def _market_hours_prices() -> None:
    n = now_npt()
    if is_trading_day(n.date()) and dt.time(10, 55) <= n.time() <= dt.time(15, 10):
        job_prices()


def schedule() -> None:
    sch = BlockingScheduler(timezone=NPT, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300})
    sch.add_job(_market_hours_prices, CronTrigger(minute="*/2", hour="10-15", day_of_week="sun,mon-fri", timezone=NPT), id="prices")
    sch.add_job(job_issues, CronTrigger(minute="5,35", hour="7-21", timezone=NPT), id="issues")
    sch.add_job(job_announcements, CronTrigger(minute="10,40", hour="7-21", timezone=NPT), id="announcements")
    sch.add_job(job_news, CronTrigger(minute="15,45", hour="6-22", timezone=NPT), id="news")
    sch.add_job(job_prices, CronTrigger(hour=15, minute=20, day_of_week="sun,mon-fri", timezone=NPT), id="eod-prices")
    sch.add_job(job_eod, CronTrigger(hour=15, minute=35, day_of_week="sun,mon-fri", timezone=NPT), id="eod")
    sch.add_job(job_digest, CronTrigger(hour=16, minute=0, day_of_week="sun,mon-fri", timezone=NPT), id="digest")
    sch.add_job(job_weekly, CronTrigger(hour=9, minute=0, day_of_week="sat", timezone=NPT), id="weekly")
    log.info("scheduler started (NPT): %s", [j.id for j in sch.get_jobs()])
    sch.start()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-once", nargs="+", metavar="JOB", help=f"one of: all {' '.join(JOBS)}")
    ap.add_argument("--schedule", action="store_true")
    args = ap.parse_args()
    init_db()
    if args.run_once:
        names = list(JOBS) if "all" in args.run_once else args.run_once
        if "all" in args.run_once:
            names.remove("weekly")
        for name in names:
            log.info("running %s", name)
            JOBS[name]()
    elif args.schedule:
        schedule()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
