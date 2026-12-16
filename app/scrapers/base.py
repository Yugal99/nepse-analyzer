"""Shared scraping plumbing: polite HTTP client, retries, snapshots, parsing helpers."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


class ScrapeError(RuntimeError):
    pass


class _HostThrottle:
    """Enforces a minimum interval between requests to the same host (thread-safe)."""

    def __init__(self, interval: float):
        self.interval = interval
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            nxt = self._last.get(host, 0.0) + self.interval
            delay = max(0.0, nxt - now)
            self._last[host] = max(now, nxt)
        if delay:
            time.sleep(delay)


class BaseScraper:
    name = "base"

    def __init__(self, client: httpx.Client | None = None):
        s = get_settings()
        self.settings = s
        self.client = client or httpx.Client(
            headers={
                "User-Agent": s.user_agent,
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=30.0,
            follow_redirects=True,
        )
        self.throttle = _HostThrottle(s.request_interval_sec)

    # -- HTTP -----------------------------------------------------------------
    def request(self, method: str, url: str, *, retries: int = 3, **kw) -> httpx.Response:
        host = urlparse(url).netloc
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            self.throttle.wait(host)
            try:
                r = self.client.request(method, url, **kw)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(f"{r.status_code}", request=r.request, response=r)
                r.raise_for_status()
                return r
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                last_exc = e
                log.warning("%s %s failed (attempt %d/%d): %s", method, url, attempt, retries, e)
                if attempt < retries:
                    time.sleep(min(2**attempt, 20))
        raise ScrapeError(f"{method} {url} failed after {retries} attempts: {last_exc}")

    def get(self, url: str, **kw) -> httpx.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> httpx.Response:
        return self.request("POST", url, **kw)

    # -- Debugging aid --------------------------------------------------------
    def snapshot(self, label: str, content: str) -> Path:
        """Save raw content when parsing fails so selectors can be fixed later."""
        d = Path(self.settings.snapshot_dir)
        d.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        p = d / f"{self.name}-{label}-{ts}.html"
        p.write_text(content, encoding="utf-8")
        return p


# -- Parsing helpers ------------------------------------------------------------
_num_re = re.compile(r"[^0-9.\-]")


def parse_num(text: str | None) -> float | None:
    if text is None:
        return None
    t = _num_re.sub("", str(text).strip())
    if t in ("", "-", ".", "-."):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def parse_date(text: str | None) -> dt.date | None:
    if not text:
        return None
    t = text.strip()
    for fmt in ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%A, %B %d, %Y", "%d %b %Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def stable_uid(*parts: object) -> str:
    raw = "|".join("" if p is None else str(p).strip().lower() for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def strip_tags(html_fragment: str | None) -> str:
    if not html_fragment:
        return ""
    return re.sub(r"<[^>]+>", "", html_fragment).strip()
