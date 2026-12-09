"""
Cheap news filter.

The whole idea of the bot is to trade moves that look like overreactions.
A move WITH a clear reason is not an overreaction, so:
  - before a LONG we look for bad news  (lawsuit, guidance cut, fraud...)
  - before a SHORT we look for good news (beat, upgrade, acquisition...)
and skip the trade if we find it.

Two layers:
  1. keyword check (free, instant)                      -> always on
  2. ask Claude to judge the headlines (costs cents)    -> config.USE_CLAUDE_FOR_NEWS

Claude only runs when the keywords found nothing, on the first slice of a name,
once per name per day: at most a couple of dozen short calls a day.
"""

import logging
import os
import re
from datetime import datetime, timedelta, timezone

from alpaca.data.historical.news import NewsClient
from alpaca.data.requests import NewsRequest

import config
from watchlist import ALIASES

log = logging.getLogger("bot.news")


def recent_headlines(news_client: NewsClient, symbol: str, hours: int | None = None) -> list[str]:
    """Headlines tagged with the symbol in the last `hours` (default NEWS_LOOKBACK_HOURS)."""
    req = NewsRequest(
        symbols=symbol,
        start=datetime.now(timezone.utc) - timedelta(hours=hours or config.NEWS_LOOKBACK_HOURS),
        limit=50,
    )
    try:
        result = news_client.get_news(req)
        items = result.data["news"] if isinstance(result.data, dict) else result.data   # alpaca-py >= 0.40 shape
    except Exception as e:  # news is a nice-to-have, never crash the loop over it
        log.warning(f"{symbol}: news fetch failed ({e}), treating as no news")
        return []
    return [n.headline for n in items if n.headline]


def mentions(headline: str, symbol: str) -> bool:
    """
    Does the headline actually talk about this company? Alpaca tags a story
    with every related ticker, so a piece on a Chinese rival gets tagged MU.
    Such sector colour goes to Claude (who is told to ignore passing mentions)
    but must not trip the blunt keyword layer.
    """
    low = headline.lower()
    names = [symbol.lower()] + [a.lower() for a in ALIASES.get(symbol, ())]
    return any(re.search(r"\b" + re.escape(n) + r"\b", low) for n in names)


def keyword_hit(headlines: list[str], keywords: list[str], symbol: str | None = None) -> str | None:
    """
    First headline that starts a word with one of the keywords, else None.
    Word-start matching, so "sued" does not fire on "pursued" and "misses"
    not on "dismisses", while "tariff" still catches "tariffs". With a
    symbol, only headlines that name the company count.
    """
    for h in headlines:
        if symbol and not mentions(h, symbol):
            continue
        low = h.lower()
        for kw in keywords:
            if re.search(r"\b" + re.escape(kw), low):
                return h
    return None


_claude = None          # created on first use so a missing key only matters if the check is on
_claude_warned = False

SYSTEM_PROMPT = """You are an analyst on a trading desk. The desk fades sharp intraday moves that look like
overreactions. Your job is to spot the moves that are NOT overreactions: the ones with a concrete, fundamental
cause in the headlines.

Count as a concrete cause: earnings or revenue results, guidance changes, analyst upgrades or downgrades,
lawsuits, regulatory or government action (DOJ, SEC, FTC, export controls, tariffs aimed at the company),
being acquired or a takeover bid for THIS company (the company buying a smaller one is not a cause unless the
deal is transformative for it), major contract wins or losses, product recalls or safety issues, executive
departures, share offerings or dilution, index inclusion or removal, short-seller reports, outages or breaches.

Do NOT count: generic "why is the stock moving" articles with no cause, market-wide or sector-wide moves,
price-target tweaks with no rating change, technical analysis, options activity, social media chatter,
coverage that mentions the company only in passing, or news older than the move.

Reply with exactly one line, nothing else:
  YES: <the cause, under 15 words>
  NO"""


def claude_client():
    """The shared Anthropic client, or None (with one warning) if it cannot be made."""
    global _claude, _claude_warned
    try:
        import anthropic
    except ImportError:
        if not _claude_warned:
            log.warning("anthropic package not installed; Claude checks skipped")
            _claude_warned = True
        return None
    if _claude is None:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            if not _claude_warned:
                log.warning("ANTHROPIC_API_KEY not set; Claude checks skipped")
                _claude_warned = True
            return None
        _claude = anthropic.Anthropic(timeout=30.0, max_retries=1)
    return _claude


def classify_with_claude(symbol: str, side: str, headlines: list[str]) -> str | None:
    """
    Ask Claude whether the headlines contain a concrete reason for the move.
    Returns a short reason string if they do (so we should NOT fade the move), else None.
    Any failure returns None: the keyword layer already ran, and a down API must never block the loop.
    """
    import anthropic
    if claude_client() is None:
        return None

    direction = "falling" if side == "long" else "rising"
    user = (f"{symbol} is {direction} sharply today. Headlines from the last {config.NEWS_LOOKBACK_HOURS} hours, "
            f"newest first:\n" + "\n".join(f"- {h}" for h in headlines[:30]))
    try:
        r = _claude.beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=1024,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",                      # if a safety classifier declines, the API retries on another model
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user}],
        )
    except anthropic.AuthenticationError as e:
        log.warning(f"Claude news check: bad ANTHROPIC_API_KEY ({e.message}); skipped")
        return None
    except anthropic.APIStatusError as e:
        log.warning(f"Claude news check: API error {e.status_code} for {symbol}; skipped")
        return None
    except anthropic.APIConnectionError as e:
        log.warning(f"Claude news check: connection error for {symbol} ({e}); skipped")
        return None
    if r.stop_reason == "refusal":
        log.warning(f"Claude news check: refused for {symbol}; skipped")
        return None
    text = next((b.text for b in r.content if b.type == "text"), "").strip()
    log.info(f"Claude on {symbol} ({direction}, {len(headlines)} headlines): {text}  "
             f"[{r.usage.input_tokens}+{r.usage.output_tokens} tok]")
    if text.upper().startswith("YES"):
        return text.partition(":")[2].strip() or "Claude judged the move as justified by news"
    return None


def move_is_justified(news_client: NewsClient, symbol: str, side: str) -> str | None:
    """
    Main entry point. side is "long" (we want to buy a dip) or "short" (fade a spike).
    Returns a reason string if the move looks justified and we should NOT trade, else None.
    """
    headlines = recent_headlines(news_client, symbol)
    if not headlines:
        return None

    keywords = config.NEGATIVE_KEYWORDS if side == "long" else config.POSITIVE_KEYWORDS
    hit = keyword_hit(headlines, keywords, symbol)
    if hit:
        return f"headline explains the move: {hit!r}"

    if config.USE_CLAUDE_FOR_NEWS:
        reason = classify_with_claude(symbol, side, headlines)
        if reason:
            return f"Claude: {reason}"

    return None
