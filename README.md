# NEPSE Analyzer

A personal, always-on tracker for the Nepal Stock Exchange:

- **Market tracking:** live prices every 2 minutes during trading hours (11:00–15:00 NPT), indices, breadth, and full daily history.
- **Buy/sell signals:** explainable rule-based scores (trend, EMA cross, RSI, MACD, volume, OBV, Bollinger squeeze, market regime, news sentiment). Each signal is backtested on that scrip's own history.
- **News:** ShareSansar news (plus any RSS feeds you add). Each article is scored once by Claude for sentiment and impact, and tagged with tickers.
- **Portfolio manager:** transactions, MeroShare CSV import, WACC, real NEPSE fees, capital gains tax, realized/unrealized P&L, one-click bonus-share credit.
- **Email alerts:**
  - New IPOs, FPOs and right shares, with a reminder when they close.
  - Bonus and dividend declarations, and book closures for stocks you hold.
  - BUY/SELL signals and target/stop hits on your holdings and watchlist.
  - High-impact news, big NEPSE moves, and broken scrapers.
  - A daily digest at 16:00 and a weekly report on Saturday.

> Signals are decision aids, not financial advice. Check each scrip's backtest page before trusting its signals.

## Data sources (web scraping)

| What | Source | How |
|---|---|---|
| Prices (live + history), indices | sharesansar.com `/today-share-price`, `/ajaxtodayshareprice`, `/market` | HTML tables |
| IPO / FPO / right / mutual fund / debenture issues | sharesansar.com `/existing-issues` | JSON endpoint behind the page |
| Bonus, dividend, book closure, AGM announcements | merolagani.com `/AnnouncementList.aspx` | HTML + regex classifier |
| News | sharesansar.com `/category/latest` (+ optional RSS) | HTML / RSS |

The official nepalstock.com API sits behind a rotating auth token (it returns 401 to plain clients), so it isn't used. Requests are rate-limited to 1 per second per host. If a parser breaks, the raw page is saved to `data/snapshots/`, and after 3 consecutive failures you get a "scraper failing" email.

## Quick start (local, SQLite)

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -e ".[dev]"
copy .env.example .env            # then fill in SMTP + (optional) ANTHROPIC_API_KEY

python -m scripts.backfill --days 1100     # ~3 years of daily prices, 15–25 min, resumable
python -m app.jobs --run-once all          # scrape everything once + compute signals
uvicorn app.web.main:app --reload          # http://127.0.0.1:8000
python -m app.jobs --schedule              # keep it running (second terminal)
```

Without SMTP settings, emails are written to `data/outbox/*.html`, so you can preview them.

**Gmail:** turn on 2-Step Verification, create an App Password at https://myaccount.google.com/apppasswords, and put it in `SMTP_PASSWORD`.

**Claude sentiment (optional):** set `ANTHROPIC_API_KEY` in `.env` (create a key in the Claude Console). It uses `claude-haiku-5-5` at low effort, one call per new article. At NEPSE news volume that costs a few cents a month. Without a key, everything else still works and the sentiment component is 0.

## Deploy on a VPS (always on)

Any small VPS (1 vCPU, 1–2 GB RAM) with Docker works.

```bash
git clone <your repo> nepse && cd nepse
cp .env.example .env && nano .env    # POSTGRES_PASSWORD, SMTP_*, DOMAIN, DASHBOARD_PASS_HASH, ...
docker run --rm caddy:2-alpine caddy hash-password --plaintext 'your-dashboard-password'
#   → paste into DASHBOARD_PASS_HASH, writing each $ as $$
docker compose up -d --build
docker compose exec worker python -m scripts.backfill --days 1100
docker compose exec worker python -m app.jobs --run-once all
```

- **Services:**
  - `web`: the dashboard.
  - `worker`: the scheduler.
  - `db`: PostgreSQL 16.
  - `caddy`: HTTPS and password login.
  - `backup`: a nightly `pg_dump` into `./backups`, kept for 14 days. Copy that folder off the server (rclone/rsync).
- **DNS:** point the `DOMAIN` A-record at the server, and Caddy obtains a TLS certificate automatically.
- **Logs:** `docker compose logs -f worker`.

## Schedule (Nepal time)

NEPSE moved from a Sun–Thu to a Mon–Fri trading week in April 2026. The jobs run Sun–Fri, and whether the market actually traded on a given day is read from the data, so holidays and any future change to the trading week are handled automatically.

| Job | When |
|---|---|
| Live prices + indices | every 2 min, 11:00–15:10, Sun–Fri |
| IPO/FPO/right issues (+ closing reminders) | :05 and :35, 07:00–21:00 daily |
| Announcements (bonus/dividend/book close/AGM) | :10 and :40, 07:00–21:00 daily |
| News + Claude sentiment | :15 and :45, 06:00–22:00 daily |
| Final prices → signals → signal alerts | 15:20 / 15:35, Sun–Fri |
| Daily digest email | 16:00, on days the market traded |
| Weekly report | Saturday 09:00 |

Run any job by hand: `python -m app.jobs --run-once prices issues announcements news eod digest`.

## How signals work

Each liquid scrip (20-day average turnover ≥ Rs 10 lakh, `MIN_TURNOVER_FOR_SIGNAL`) gets a score from −100 to +100:

| Component | Points | Fires when |
|---|---|---|
| Price trend | ±10 | close above/below the 50-day average |
| Long trend | ±10 | 50-day average above/below the 200-day average |
| EMA cross | ±10 | EMA20 crosses EMA50 (last 3 sessions) |
| RSI(14) | ±15 | below 30 and turning up / above 70 and turning down (+5 for healthy 50–65 momentum) |
| MACD | ±10 | histogram crosses zero (last 3 sessions) |
| Volume | ±10 | volume above 2× the 20-day average on an up/down day |
| OBV | ±5 | 10-day on-balance-volume slope |
| Bollinger | ±10 | breakout after a volatility squeeze |
| Market regime | +5 / −10 | NEPSE (or the equal-weight breadth proxy) above/below a rising 50-day average |
| News sentiment | ±20 | Claude-scored news over 7 days, weighted by impact |

- **Actions:** BUY if the score is ≥ 60 and SELL if it is ≤ −60. Both thresholds are configurable.
- **Falling market:** scores are capped at 40, so no BUY is issued.
- **Stop and target:** the stop is close − 2×ATR and the target is close + 3×ATR.
- **Tuning:** weights are in `app/analysis/signals.py` (`WEIGHTS`).
- **Stock pages:** each shows a backtest (entry the next session; exit on SELL, stop, target or 30 sessions; net of about 0.85% round-trip costs) and a per-rule "did this rule work here?" table. Use that evidence to tune.

### What the backtest says (Dec 2026, 261 liquid scrips, Dec 2023 → Dec 2026)

`python -m scripts.backtest_report --thresholds 30 40 50 60 --split 2025-06-15`

| BUY ≥ | trades | win % | avg net / trade |
|---|---|---|---|
| 40 | 882 | 43.0 | −0.21% |
| 50 | 106 | 50.9 | +0.39% |
| 60 (default) | 10 | 40.0 | −1.27% |

- **Weak edge:** these classic technical rules have little, inconsistent edge on NEPSE. Most rules point the right way in one half of the history and the wrong way in the other. The market-regime rule, for example, scored +1.8% over baseline before mid-2025 and −3.7% after.
- **Defaults are deliberately strict:** the high ±60 thresholds keep alerts rare.
- **How to use the signals:** treat them as a screen that points you at scrips worth a closer look, not as automatic buy/sell orders.
- **Re-tuning:** rerun the report as history grows. Only change a weight when its effect holds on both sides of the split, or you're just fitting noise.

## Portfolio notes

- **Cost basis:** WACC per scrip, as MeroShare does it.
  - IPO, FPO and right shares enter at the issue price.
  - Bonus shares enter at Rs 100.
  - BUY and SELL fees are calculated from the NEPSE slabs in `app/portfolio/costs.py`: 0.36% → 0.24% commission, a 0.015% SEBON fee and a Rs 25 DP charge.
- **Capital gains tax:** 7.5% if held ≤ 365 days and 5% if held longer, by FIFO lots. These rates change with budgets, so check them against your broker bill and edit `costs.py` if needed.
- **MeroShare CSV:** "My Transaction History" has no prices. IPO, bonus and right rows get Rs 100, and the dashboard asks you to fill in buy/sell prices.
- **Bonus credits:** when MeroLagani posts "Price adjusted for X% bonus" for a scrip you held, the Portfolio page offers a one-click bonus credit.

## Development

```bash
pytest                 # parsers are tested against real saved pages in tests/fixtures
alembic revision --autogenerate -m "change"   # after editing app/db/models.py
alembic upgrade head
```

A local SQLite DB created before Alembic was set up can be marked as current with `alembic stamp head`.

## Layout

```
app/
  scrapers/    sharesansar.py, merolagani.py, news_portals.py, base.py (throttle, retries, snapshots)
  analysis/    indicators.py, signals.py, backtest.py, market_breadth.py, sentiment.py (Claude)
  portfolio/   costs.py, service.py (WACC/P&L/CGT), importers.py
  alerts/      rules.py (what triggers emails), emailer.py (SMTP + dedupe), templates/
  web/         main.py (FastAPI), templates/, static/
  ingest.py    upserts + scraper run tracking
  jobs.py      scheduler + CLI
scripts/backfill.py
```
