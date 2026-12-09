"""
The news lean: Claude reads each name's own headlines and tilts that name.

The bias meter (bias_meter.py) answers "which side should the desk lean
today?" for the whole market. This module asks the same question per name:
on the same schedule (config.BIAS_METER_TIMES) it collects the last
config.NEWS_LEAN_LOOKBACK_HOURS of headlines that actually mention each
watchlist company and asks Claude, in one call for the whole list, for a lean
between -1 and +1 per name plus a one-line reason.

  +0.5  the story is good for the name: buy its dips bigger, short its spikes smaller
  -0.5  the story is bad: smaller dip buys, bigger shorts
   0.0  no news that matters (the default, also for names with no headlines)

The lean is clamped to +/- config.NEWS_LEAN_MAX and turned into budget
multipliers by strategy.news_lean(): long x(1 + lean), short x(1 - lean).
It sits on top of the per-name tilt in the watchlist and the market bias, so
a name with a positive lean on a lean-short day still gets a smaller long than
on a neutral day, just less small than its neighbours. The ladder still only
fires on a price move; the lean changes size and side, never the trigger.

The news veto in news.py is unchanged: at the first slice Claude is still asked
whether the move is explained, and a yes still skips the name for the day.

Readings are journaled as kind='news_lean' (one event per name with a non-zero
lean, plus one summary event) and restored from the journal after a restart.
Any failure keeps the previous reading; with no reading every lean is 0.
"""

import json
import logging
import re
from datetime import datetime

import config
from sessions import ET

log = logging.getLogger("bot.lean")

_values: dict[str, tuple[float, str]] = {}   # symbol -> (lean, reason)
_last_run: datetime | None = None

SYSTEM_PROMPT = """You are the strategist on a trading desk that fades sharp intraday moves in large-cap US tech:
it buys sharp dips and shorts sharp spikes, scaling in, flat by the close. For each company below, read its
recent headlines and say whether the news tilts the odds for today.

Output a lean between -1 and +1 per company:
  +1.0  clearly good, lasting news (strong earnings beat and raise, big contract, upgrade cycle): buy its dips
        at full confidence, do not short its spikes
  +0.5  moderately good news
   0.0  nothing that matters: routine coverage, analyst chatter, sector colour, stories about other companies
  -0.5  moderately bad news
  -1.0  clearly bad, lasting news (guidance cut, probe, lost customer, major outage): short its spikes, do not
        buy its dips

Be conservative. Most names most days are 0. Only a concrete, company-specific, still-unfolding story moves
the lean. Headlines that merely report the stock price moving are not news. Ignore passing mentions where
the company is not the subject. Reply with JSON only, nothing else, one entry per ticker you were given:
  {"TICKER": {"lean": <number>, "reason": "<under 20 words, or empty when 0>"}, ...}"""


def current(symbol: str) -> tuple[float, str]:
    """(lean in force for this name, reason). 0 until a reading exists."""
    if not config.NEWS_LEAN:
        return 0.0, ""
    return _values.get(symbol, (0.0, ""))


def active() -> dict[str, tuple[float, str]]:
    """Every name with a non-zero lean right now."""
    return {s: v for s, v in _values.items() if v[0] != 0}


def due(now: datetime) -> bool:
    """Same schedule as the bias meter."""
    if not config.NEWS_LEAN:
        return False
    et = now.astimezone(ET)
    for hhmm in config.BIAS_METER_TIMES:
        h, m = (int(x) for x in hhmm.split(":"))
        slot = et.replace(hour=h, minute=m, second=0, microsecond=0)
        if slot <= et and (_last_run is None or _last_run.astimezone(ET) < slot):
            return True
    return False


def gather(news_client, symbols: list[str]) -> dict[str, list[str]]:
    """Headlines per name that actually mention the company, newest first, capped."""
    import news as news_mod
    out = {}
    for sym in symbols:
        heads = news_mod.recent_headlines(news_client, sym, hours=config.NEWS_LEAN_LOOKBACK_HOURS)
        heads = [h for h in heads if news_mod.mentions(h, sym)]
        if heads:
            out[sym] = heads[:12]
    return out


def read(news_client, symbols: list[str], now: datetime) -> dict[str, tuple[float, str]] | None:
    """One reading for the whole list. Returns {symbol: (lean, reason)} or None if Claude could not be asked."""
    import news as news_mod
    client = news_mod.claude_client()
    if client is None:
        return None
    import anthropic
    heads = gather(news_client, symbols)
    if not heads:
        log.info("NEWS LEAN: no company headlines on any name; all leans 0")
        return {s: (0.0, "") for s in symbols}
    payload = {
        "now_new_york": now.astimezone(ET).strftime("%A %Y-%m-%d %H:%M"),
        "lookback_hours": config.NEWS_LEAN_LOOKBACK_HOURS,
        "headlines_newest_first": heads,
    }
    try:
        r = client.beta.messages.create(
            model=config.CLAUDE_MODEL, max_tokens=1500, output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": json.dumps(payload, indent=1)}],
        )
    except anthropic.APIError as e:
        log.warning(f"news lean: Claude call failed ({e}); keeping the previous reading")
        return None
    text = next((b.text for b in r.content if b.type == "text"), "")
    m = re.search(r"\{.*\}", text, re.S)
    try:
        obj = json.loads(m.group(0)) if m else {}
    except Exception:
        log.warning(f"news lean: could not parse {text!r}; keeping the previous reading")
        return None
    cap = config.NEWS_LEAN_MAX
    out = {s: (0.0, "") for s in symbols}
    for sym, v in obj.items():
        if sym not in out or not isinstance(v, dict):
            continue
        try:
            lean = max(-cap, min(cap, float(v.get("lean", 0))))
        except (TypeError, ValueError):
            continue
        out[sym] = (lean, str(v.get("reason", "")).strip()[:160]) if lean != 0 else (0.0, "")
    log.info(f"news lean: {len(heads)} names had headlines  [{r.usage.input_tokens}+{r.usage.output_tokens} tok]")
    return out


def maybe_update(news_client, symbols: list[str], now: datetime, journal=None, market_bias: float | None = None) -> bool:
    """Run a reading if one is due. Returns True if any lean changed."""
    global _values, _last_run
    if not due(now):
        return False
    _last_run = now
    result = read(news_client, symbols, now)
    if result is None:
        return False
    changed = any(result.get(s, (0.0, ""))[0] != _values.get(s, (0.0, ""))[0] for s in set(result) | set(_values))
    _values = result
    tilted = {s: v for s, v in result.items() if v[0] != 0}
    if tilted:
        for sym, (lean, reason) in sorted(tilted.items(), key=lambda kv: -abs(kv[1][0])):
            log.info(f"NEWS LEAN {sym} {lean:+.2f}: {reason}")
            if journal:
                journal("news_lean", now, sym, reason=reason, name_bias=lean, extended=None, bias=market_bias)
    else:
        log.info("NEWS LEAN: nothing moves any name today")
    if journal:
        journal("news_lean", now, None, reason=f"{len(tilted)} of {len(symbols)} names tilted", extended=None,
                bias=market_bias)
    return changed


def restore(values: dict[str, tuple[float, str]], at: datetime) -> None:
    """After a restart: pick up today's last reading from the journal instead of asking again."""
    global _values, _last_run
    _values, _last_run = dict(values), at
