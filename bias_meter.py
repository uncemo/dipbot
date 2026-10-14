"""
The bias meter: the bot reads the market itself and sets BIAS.

Three times a day (config.BIAS_METER_TIMES, New York time) it gathers what a
desk strategist would glance at before sizing longs vs shorts:

  - SPY and QQQ: today's move, 5-day and 20-day change, distance from the
    20-day average
  - breadth on our own watchlist: how many names are up vs down today
  - the last ~18 hours of market-wide headlines from Alpaca's news feed

and asks Claude for one number between -1 and +1 plus a one-line reason.
Positive = favour buying dips (dips get bought in this tape), negative =
favour shorting spikes (rallies fade). The answer is clamped to
+/- config.BIAS_METER_MAX, logged, journaled, and used as the BIAS dial until
the next reading. config.BIAS is the fallback when the meter is off or fails.
"""

import json
import logging
import re
from datetime import datetime, time, timedelta, timezone

import config
from sessions import ET

log = logging.getLogger("bot.bias")

_value: float | None = None       # None = no reading yet; config.BIAS applies
_reason: str = ""
_last_run: datetime | None = None

SYSTEM_PROMPT = """You are the strategist on a trading desk that fades sharp intraday moves in large-cap US tech:
it buys sharp dips and shorts sharp spikes, scaling in, flat by the close. Your one job is to say which side the
desk should lean today.

Output a bias between -1 and +1:
  +1.0  longs only: this is a tape where every dip gets bought and spikes keep going
  +0.5  lean long: favour buying dips, half size on shorts
   0.0  no view: trade both sides equally
  -0.5  lean short: favour fading rallies, half size on dip buys
  -1.0  shorts only: a tape where rallies fail and dips keep falling

Lean on: trend (5 and 20 day), where the indexes sit vs their 20-day average, today's gap and breadth, and
market-wide news with real weight (Fed, CPI, jobs, tariffs, war, mega-cap earnings, index-level shocks).
Be conservative: |bias| above 0.5 only when trend and news agree clearly. Single-stock stories do not move
the bias. Reply with JSON only, nothing else:
  {"bias": <number>, "reason": "<under 25 words>"}"""


def current() -> tuple[float, str]:
    """(bias in force, reason). config.BIAS until the meter has a reading."""
    if config.BIAS_METER and _value is not None:
        return _value, _reason
    return config.BIAS, "manual"


def due(now: datetime) -> bool:
    """Has a scheduled reading time passed since the last run today?"""
    if not config.BIAS_METER:
        return False
    et = now.astimezone(ET)
    for hhmm in config.BIAS_METER_TIMES:
        h, m = (int(x) for x in hhmm.split(":"))
        slot = et.replace(hour=h, minute=m, second=0, microsecond=0)
        if slot <= et and (_last_run is None or _last_run.astimezone(ET) < slot):
            return True
    return False


# ---------- inputs ----------

def index_stats(broker, symbols: list[str], now: datetime) -> dict[str, dict]:
    """Day move (if a fresh print exists), 5d and 20d change, distance from the 20-day average."""
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    today = now.astimezone(ET).date()
    start = datetime.combine(today - timedelta(days=45), time.min, tzinfo=ET)
    bars = broker.data.get_stock_bars(StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Day,
                                                        start=start, feed=broker.feed))
    fresh = broker.snapshots(symbols, today, now)
    out = {}
    for sym in symbols:
        closes = [float(b.close) for b in sorted(bars.data.get(sym, []), key=lambda b: b.timestamp)
                  if b.timestamp.astimezone(ET).date() < today]
        if len(closes) < 21:
            continue
        last = closes[-1]
        avg20 = sum(closes[-20:]) / 20
        stat = {"5d_pct": round((last / closes[-6] - 1) * 100, 2), "20d_pct": round((last / closes[-21] - 1) * 100, 2),
                "vs_20d_avg_pct": round((last / avg20 - 1) * 100, 2)}
        if sym in fresh:
            stat["today_pct"] = round((fresh[sym][0] / fresh[sym][1] - 1) * 100, 2)
        out[sym] = stat
    return out


def breadth(broker, symbols: list[str], now: datetime) -> dict:
    fresh = broker.snapshots(symbols, now.astimezone(ET).date(), now)
    moves = [(p / c - 1) * 100 for p, c in fresh.values()]
    if not moves:
        return {"names_with_prices": 0}
    return {"names_with_prices": len(moves), "up": sum(m > 0 for m in moves), "down": sum(m < 0 for m in moves),
            "avg_move_pct": round(sum(moves) / len(moves), 2),
            "big_movers": sum(abs(m) >= 3 for m in moves)}


def market_headlines(news_client, hours: int = 18, limit: int = 40) -> list[str]:
    from alpaca.data.requests import NewsRequest
    try:
        res = news_client.get_news(NewsRequest(start=datetime.now(timezone.utc) - timedelta(hours=hours), limit=limit))
        items = res.data["news"] if isinstance(res.data, dict) else res.data
        return [n.headline for n in items if n.headline]
    except Exception as e:
        log.warning(f"market news fetch failed ({e})")
        return []


# ---------- the reading ----------

def read(broker, news_client, symbols: list[str], now: datetime) -> tuple[float, str] | None:
    """One reading. Returns (bias, reason) or None if Claude could not be asked."""
    import news as news_mod
    client = news_mod.claude_client()
    if client is None:
        return None
    import anthropic
    payload = {
        "now_new_york": now.astimezone(ET).strftime("%A %Y-%m-%d %H:%M"),
        "indexes": index_stats(broker, ["SPY", "QQQ"], now),
        "watchlist_breadth": breadth(broker, symbols, now),
        "market_headlines_newest_first": market_headlines(news_client)[:40],
    }
    try:
        r = client.beta.messages.create(
            model=config.CLAUDE_MODEL, max_tokens=300, output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": json.dumps(payload, indent=1)}],
        )
    except anthropic.APIError as e:
        log.warning(f"bias meter: Claude call failed ({e}); keeping the previous reading")
        return None
    text = next((b.text for b in r.content if b.type == "text"), "")
    m = re.search(r"\{.*\}", text, re.S)
    try:
        obj = json.loads(m.group(0)) if m else {}
        bias = float(obj["bias"])
        reason = str(obj.get("reason", "")).strip()[:200]
    except Exception:
        log.warning(f"bias meter: could not parse {text!r}; keeping the previous reading")
        return None
    cap = config.BIAS_METER_MAX
    return max(-cap, min(cap, bias)), reason


def maybe_update(broker, news_client, symbols: list[str], now: datetime, journal=None) -> bool:
    """Run a reading if one is due. Returns True if the bias changed."""
    global _value, _reason, _last_run
    if not due(now):
        return False
    _last_run = now
    result = read(broker, news_client, symbols, now)
    if result is None:
        return False
    bias, reason = result
    changed = _value is None or abs(bias - _value) > 1e-9
    _value, _reason = bias, reason
    lean = "longs only" if bias >= 1 else "shorts only" if bias <= -1 else "lean long" if bias > 0 else "lean short" if bias < 0 else "neutral"
    log.info(f"BIAS METER {bias:+.2f} ({lean}): {reason}")
    if journal:
        journal("bias", now, reason=reason, extended=None, bias=bias)
    return changed


def restore(value: float, reason: str, at: datetime) -> None:
    """After a restart: pick up today's last reading from the journal instead of asking again."""
    global _value, _reason, _last_run
    _value, _reason, _last_run = value, reason, at
