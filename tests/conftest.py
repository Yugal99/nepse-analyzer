import os
from pathlib import Path

# Must be set before any app module creates the engine / settings.
TEST_DB = Path(__file__).resolve().parent.parent / "data" / "test.db"
TEST_DB.parent.mkdir(exist_ok=True)
if TEST_DB.exists():
    TEST_DB.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["EMAIL_ENABLED"] = "false"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["SMTP_USER"] = ""

import pytest  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixture_text():
    return lambda name: (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def db():
    from app.db.models import Base
    from app.db.session import SessionLocal, engine

    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture
def outbox(monkeypatch):
    """Capture emails instead of sending."""
    sent = []
    import app.alerts.emailer as em

    def fake_send(subject, html):
        sent.append((subject, html))
        return True

    monkeypatch.setattr(em, "send_email", fake_send)
    return sent
