"""
Cheap news filter.

The whole idea of the bot is to trade moves that look like overreactions.
A move WITH a clear reason is not an overreaction, so:
  - before a LONG we look for bad news  (lawsuit, guidance cut, fraud...)
  - before a SHORT we look for good news (beat, upgrade, acquisition...)
and skip the trade if we find it.

Two layers:
  1. keyword check (free, instant)                      -> always on
  2. ask Claude to judge the headlines (costs cents)    -> stub, off by default
"""

import logging
from datetime import datetime, timedelta, timezone

from alpaca.data.historical.news import NewsClient
from alpaca.data.requests import NewsRequest

import config

log = logging.getLogger("bot.news")


def recent_headlines(news_client: NewsClient, symbol: str) -> list[str]:
    """Headlines mentioning the symbol in the last NEWS_LOOKBACK_HOURS."""
    req = NewsRequest(
        symbols=symbol,
        start=datetime.now(timezone.utc) - timedelta(hours=config.NEWS_LOOKBACK_HOURS),
        limit=50,
    )
    try:
        result = news_client.get_news(req)
        items = result.data["news"] if isinstance(result.data, dict) else result.data   # alpaca-py >= 0.40 shape
    except Exception as e:  # news is a nice-to-have, never crash the loop over it
        log.warning(f"{symbol}: news fetch failed ({e}), treating as no news")
        return []
    return [n.headline for n in items if n.headline]


def keyword_hit(headlines: list[str], keywords: list[str]) -> str | None:
    """Return the first headline containing any of the keywords, else None."""
    for h in headlines:
        low = h.lower()
        for kw in keywords:
            if kw in low:
                return h
    return None


def classify_with_claude(symbol: str, side: str, headlines: list[str]) -> bool:
    """
    STUB. Return True if the news explains the move well enough that we
    should NOT fade it.

    To wire this up:
      pip install anthropic, set ANTHROPIC_API_KEY in .env, then roughly:

        from anthropic import Anthropic
        client = Anthropic()
        direction = "falling" if side == "long" else "rising"
        prompt = (f"Headlines for {symbol} in the last few hours:\\n"
                  + "\\n".join(f"- {h}" for h in headlines)
                  + f"\\n\\nIs there a concrete fundamental reason (earnings, guidance, "
                    f"lawsuit, deal, upgrade/downgrade...) that justifies the stock "
                    f"{direction} sharply today? Answer only YES or NO.")
        msg = client.messages.create(model="claude-haiku-4-5", max_tokens=5,
                                     messages=[{"role": "user", "content": prompt}])
        return msg.content[0].text.strip().upper().startswith("YES")

    Use a small, cheap model: this runs on every candidate move.
    """
    return False


def move_is_justified(news_client: NewsClient, symbol: str, side: str) -> str | None:
    """
    Main entry point. side is "long" (we want to buy a dip) or "short" (fade a spike).
    Returns a reason string if the move looks justified and we should NOT trade, else None.
    """
    headlines = recent_headlines(news_client, symbol)
    if not headlines:
        return None

    keywords = config.NEGATIVE_KEYWORDS if side == "long" else config.POSITIVE_KEYWORDS
    hit = keyword_hit(headlines, keywords)
    if hit:
        return f"headline explains the move: {hit!r}"

    if config.USE_CLAUDE_FOR_NEWS and classify_with_claude(symbol, side, headlines):
        return "Claude judged the move as justified by news"

    return None
