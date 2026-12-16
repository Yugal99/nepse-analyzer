"""News sentiment scoring with Claude (structured output, one call per new article).

Each article is analysed once and the result is stored on the `news` row, so re-runs cost nothing.
Claude Haiku 5.5 at low effort is ~$0.10/M input tokens — a few rupees a month for NEPSE news volume.
"""
from __future__ import annotations

import logging
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from app.config import get_settings

log = logging.getLogger(__name__)

SYSTEM = """You analyse Nepali stock-market (NEPSE) news for an individual investor.
For each article, identify the listed companies it is materially about (use their NEPSE ticker
symbols from the provided list; return an empty list for market-wide or non-company news),
and judge the likely short-term price impact.

sentiment: -1.0 (very negative for the stock/market) .. 0 (neutral) .. +1.0 (very positive).
impact: 0.0 (trivial, e.g. routine notices, CSR, staff appointments) .. 1.0 (major: earnings
surprise, large bonus/dividend, regulatory action, merger, fraud, rating change).
Be conservative: most routine news is near 0 sentiment and below 0.3 impact."""


class ArticleAnalysis(BaseModel):
    symbols: list[str] = Field(description="NEPSE ticker symbols materially affected; may be empty")
    scope: Literal["company", "sector", "market", "irrelevant"]
    # Ranges are enforced by clamping below rather than ge/le, so one out-of-range value can't
    # fail validation and drop the article.
    sentiment: float = Field(description="-1.0 (very negative) to 1.0 (very positive)")
    impact: float = Field(description="0.0 (trivial) to 1.0 (major)")
    summary: str = Field(description="One sentence, plain English, what an investor should know")


def _client() -> anthropic.Anthropic | None:
    key = get_settings().anthropic_api_key
    return anthropic.Anthropic(api_key=key) if key else None


def analyze_article(
    title: str, body: str | None, known_symbols: list[str], client: anthropic.Anthropic | None = None
) -> ArticleAnalysis | None:
    client = client or _client()
    if client is None:
        return None
    text = f"Title: {title}\n\n{(body or '')[:6000]}"
    try:
        resp = client.messages.parse(
            model=get_settings().sentiment_model,
            max_tokens=1024,
            system=SYSTEM,
            output_config={"effort": "low"},
            output_format=ArticleAnalysis,
            messages=[
                {
                    "role": "user",
                    "content": f"Valid symbols: {', '.join(known_symbols)}\n\nArticle:\n{text}",
                }
            ],
        )
    except anthropic.RateLimitError:
        log.warning("Claude rate limited; will retry article next run")
        return None
    except anthropic.APIStatusError as e:
        log.error("Claude API error %s: %s", e.status_code, e.message)
        return None
    except anthropic.APIConnectionError as e:
        log.error("Claude connection error: %s", e)
        return None
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        log.warning("No sentiment for %r (stop_reason=%s)", title, resp.stop_reason)
        return None
    out = resp.parsed_output
    valid = set(known_symbols)
    out.symbols = list(dict.fromkeys(s.upper() for s in out.symbols if s.upper() in valid))
    out.sentiment = max(-1.0, min(1.0, out.sentiment))
    out.impact = max(0.0, min(1.0, out.impact))
    return out
