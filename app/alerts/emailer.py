"""Email delivery with de-duplication via the alerts_sent table."""
from __future__ import annotations

import datetime as dt
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import AlertSent

log = logging.getLogger(__name__)

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["html"]),
)
_env.filters["money"] = lambda v: "—" if v is None else f"Rs {v:,.2f}"
_env.filters["num"] = lambda v, d=2: "—" if v is None else f"{v:,.{d}f}"
_env.filters["pct"] = lambda v: "—" if v is None else f"{v:+.2f}%"


def render(template: str, **ctx) -> str:
    s = get_settings()
    return _env.get_template(template).render(title=s.web_title, now=dt.datetime.now(), **ctx)


def _html_to_text(html: str) -> str:
    text = re.sub(r"<(br|/p|/tr|/h\d|/li)[^>]*>", "\n", html, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def send_email(subject: str, html: str) -> bool:
    """Send via SMTP. Without SMTP config, writes the email to data/outbox/ for inspection."""
    s = get_settings()
    if not (s.email_enabled and s.smtp_user and s.smtp_password and s.alert_to_email):
        out = Path("data/outbox")
        out.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9]+", "-", subject)[:80]
        p = out / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{safe}.html"
        p.write_text(html, encoding="utf-8")
        log.info("SMTP not configured; email saved to %s", p)
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = s.smtp_from or s.smtp_user
    msg["To"] = s.alert_to_email
    msg.set_content(_html_to_text(html))
    msg.add_alternative(html, subtype="html")
    ctx = ssl.create_default_context()
    if s.smtp_port == 465:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ctx, timeout=30) as smtp:
            smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
            smtp.starttls(context=ctx)
            smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    log.info("Email sent: %s", subject)
    return True


def already_sent(s: Session, key: str) -> bool:
    return s.scalar(select(AlertSent.id).where(AlertSent.key == key[:200])) is not None


def send_once(s: Session, keys: list[str] | str, kind: str, subject: str, html: str) -> bool:
    """Send unless every key was already sent; record all keys. Returns True if an email went out."""
    keys = [keys] if isinstance(keys, str) else keys
    fresh = [k for k in dict.fromkeys(keys) if not already_sent(s, k)]
    if not fresh:
        return False
    delivered = send_email(subject, html)
    for k in fresh:
        s.add(AlertSent(key=k[:200], kind=kind, subject=subject[:300], delivered=delivered))
    s.commit()
    return True
