"""
Dip bot: fades sharp intraday moves in a hand-picked tech watchlist by scaling
in. Buys dips in slices as they deepen, shorts spikes the same way (optional),
exits on a partial reversal or a stop, and is always flat before the day ends
(after-hours included when config.EXTENDED_HOURS is on).

Run:
  python main.py              trade on the Alpaca paper account
  python main.py --dry-run    same loop, logs decisions, places no orders
  python main.py --once       one scan then exit (handy for testing)

Everything configurable lives in config.py and watchlist.py.
"""

import argparse
import logging
import os
import sys
import time
from collections import Counter
from datetime import date, datetime

from dotenv import load_dotenv
from alpaca.data.historical.news import NewsClient

import bias_meter
import news_lean
import config
import db
import earnings
import strategy
from broker import Broker, TodayActivity
from news import move_is_justified
from sessions import ET, TradingDay
from watchlist import WATCHLIST

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(message)s",
    handlers=[logging.FileHandler("trades.log"), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("bot")
for noisy in ("httpx", "httpx2", "anthropic", "yfinance", "peewee"):
    logging.getLogger(noisy).setLevel(logging.WARNING)   # keep trades.log about trades

SYMBOLS = list(WATCHLIST)
QUOTE_SYMBOLS = SYMBOLS + [s for s in {config.MARKET_SYMBOL, config.MARKET_BIAS_SYMBOL} if s and s not in WATCHLIST]


_had_prices = True   # so the "no fresh prices" line is logged once per dry spell, not every 15 s


def journal_exits(closed, reason: str, today: TodayActivity, prices, market_move: float, now: datetime,
                  extended: bool) -> None:
    for pos, price in closed:
        prev_close = prices[pos.symbol][1] if pos.symbol in prices else None
        day_move = strategy.pct_change(price, prev_close) if prev_close else None
        db.event("exit", now, pos.symbol, pos.side, today.slices.get(pos.symbol), pos.market_value, price, reason,
                 day_move, market_move, extended=extended)


def close_the_books(broker: Broker, day: date) -> None:
    """End of day: real fills from Alpaca into the trades table, and the day's row."""
    if not db.enabled():
        return
    try:
        fills = broker.fills(day)
        n = db.sync_trades(day, fills)
        trips = [t for t in db.round_trips(fills) if t["closed_at"] is not None]
        acct = broker.account()
        db.upsert_day(day, acct.day_start_equity, acct.equity, len(trips), sum(1 for t in trips if t["pnl"] > 0))
        log.info(f"Journal: {n} round trip(s) written for {day}, equity ${acct.equity:,.0f} vs ${acct.day_start_equity:,.0f}")
    except Exception as e:
        log.warning(f"Journal: end-of-day sync failed ({e})")


def scan(broker: Broker, news_client: NewsClient, today: TodayActivity, skip_news: set[str],
         now: datetime, extended: bool, entries: bool = True) -> bool:
    """
    One pass over the watchlist: manage open positions, then add or open slices.
    Returns True if a slice was placed, so the loop can come straight back for the next one.
    extended=True outside 9:30-16:00 ET: orders become marketable limits.
    entries=False (first minutes after a session starts): exits still run every scan, no new slices.
    """
    global _had_prices
    today_date = now.astimezone(ET).date()
    pending, cancelled = broker.pending_orders(now)   # cancels stale limits too
    if cancelled:
        fresh = broker.today_activity()              # a cancelled entry is not a slice: recount from Alpaca
        today.slices, today.exited = fresh.slices, fresh.exited | today.exited
    held = broker.positions()
    prices = broker.snapshots(QUOTE_SYMBOLS, today_date, now)
    if not prices:
        if _had_prices:
            log.info("No fresh prices for any name (thin tape outside regular hours); waiting")
        _had_prices = False
        return False
    _had_prices = True
    acct = broker.account()
    equity, buying_power = acct.equity, acct.buying_power
    budget = equity * config.PER_NAME_PCT_OF_EQUITY / 100
    placed = False
    long_value = sum(p.market_value for p in held.values() if p.side == "long")
    short_value = sum(p.market_value for p in held.values() if p.side == "short")

    # index move of the day; everything below is measured in excess of it
    market_move = 0.0
    why_no_entries = f"session just started, no new slices for {config.SKIP_FIRST_MINUTES} min"
    if config.MARKET_SYMBOL:
        if config.MARKET_SYMBOL in prices:
            market_move = strategy.pct_change(*prices[config.MARKET_SYMBOL])
        else:
            # without the index we cannot tell a name's own move from the market's: exits only this scan
            log.warning(f"no {config.MARKET_SYMBOL} price in the last {config.MARKET_PRICE_MAX_AGE_SECONDS // 60} min; "
                        f"no new slices this scan")
            entries, why_no_entries = False, f"no {config.MARKET_SYMBOL} price"

    # S&P tape: trades fighting a strong tape get a smaller budget (or none)
    bias_now, _ = bias_meter.current()                                 # the BIAS dial, or the meter's reading
    long_mult, short_mult = strategy.direction_bias(bias_now)
    if config.MARKET_BIAS_SYMBOL or config.MARKET_BIAS_MANUAL:
        sp_move = strategy.pct_change(*prices[config.MARKET_BIAS_SYMBOL]) if config.MARKET_BIAS_SYMBOL in prices else 0.0
        tape_long, tape_short = strategy.market_bias(sp_move, config.MARKET_BIAS_MANUAL)
        long_mult, short_mult = long_mult * tape_long, short_mult * tape_short

    # 1. exits first, so a stop never waits behind a new entry
    for sym, pos in list(held.items()):
        if sym not in prices or sym not in WATCHLIST or sym in pending:
            continue
        price, prev_close = prices[sym]
        reason = strategy.exit_signal(price, prev_close, pos.avg_entry, pos.side, WATCHLIST[sym].step, market_move)
        if reason is None and sym in today.first_entry:
            minutes_open = (now - today.first_entry[sym]).total_seconds() / 60
            if strategy.is_stale(minutes_open, today.slices[sym]):
                reason = f"stale after {minutes_open:.0f}m at {today.slices[sym]} slice(s)"
        if reason:
            pnl = strategy.pct_change(price, pos.avg_entry) * (-1 if pos.side == "short" else 1)
            broker.exit(sym, f"{reason} {pnl:+.2f}% on avg entry {pos.avg_entry:.2f}", price, extended)
            db.event("exit", now, sym, pos.side, today.slices[sym], pos.market_value, price, reason.split(" ")[0],
                     strategy.pct_change(price, prev_close), market_move, extended=extended, bias=bias_now)
            held.pop(sym)
            today.exited.add(sym)
            today.slices[sym] = 0
            today.first_entry.pop(sym, None)
            if pos.side == "long":
                long_value -= pos.market_value
            else:
                short_value -= pos.market_value

    # 2. entries and add-ons, unless the session just started or the day's loss limit has been hit
    if not entries:
        log.info(f"Exits only this scan ({why_no_entries})  equity ${equity:,.0f}  open {len(held)}")
        return False
    if strategy.daily_loss_hit(equity, acct.day_start_equity):
        if not today.halted:
            log.warning(f"Daily loss limit hit: equity ${equity:,.0f} vs ${acct.day_start_equity:,.0f} at the start "
                        f"({strategy.pct_change(equity, acct.day_start_equity):+.2f}%); no new slices today"
                        f"{', closing everything' if config.DAILY_LOSS_FLATTEN else ''}")
            today.halted = True
            db.event("halt", now, reason=f"daily loss {strategy.pct_change(equity, acct.day_start_equity):+.2f}%",
                     extended=extended, bias=bias_now)
        if config.DAILY_LOSS_FLATTEN and held:
            left, closed = broker.flatten("daily loss limit", prices, pending, extended)
            journal_exits(closed, "daily_loss", today, prices, market_move, now, extended)
            for sym in list(held):
                today.exited.add(sym)
                today.slices[sym] = 0
                today.first_entry.pop(sym, None)
            held = {} if left == 0 else held
        log.info(f"equity ${equity:,.0f}  cash ${acct.cash:,.0f}  buying power ${buying_power:,.0f}  open {len(held)}  HALTED")
        return False

    for sym, name in WATCHLIST.items():
        step = name.step
        if sym not in prices or sym in skip_news or sym in pending:
            continue
        if config.ONE_ROUND_PER_SYMBOL_PER_DAY and sym in today.exited:
            continue

        price, prev_close = prices[sym]
        side, wanted = strategy.slices_wanted(price, prev_close, step, market_move)
        have = today.slices[sym]
        if side is None or wanted <= have:
            continue
        # biases: the name's own tilt for this side times the S&P tape read; 0 means leave it
        lean, lean_reason = news_lean.current(sym)                     # this name's own news, from Claude
        lean_long, lean_short = strategy.news_lean(lean, config.NEWS_LEAN_MAX)
        bias = (name.long * long_mult * lean_long) if side == "long" else (name.short * short_mult * lean_short)
        if bias <= 0:
            continue
        name_budget = budget * bias
        if sym in held and held[sym].side != side:
            continue  # flipped direction while holding; let the exit logic deal with it
        if sym not in held and len(held) >= config.MAX_OPEN_POSITIONS:
            continue  # cap reached: no new names, but names already held still get their add-ons

        raw = strategy.pct_change(price, prev_close)
        move = raw - market_move

        # first slice only: earnings blackout and news check. If the move is explained, leave it all day
        if have == 0:
            if earnings.blocked_today(sym, today_date):
                log.info(f"SKIP  {sym} {raw:+.1f}% but earnings blackout today")
                skip_news.add(sym)
                db.event("skip", now, sym, side, reason="earnings blackout", day_move=raw, market_move=market_move,
                         name_bias=bias, extended=extended, bias=bias_now)
                continue
            justified = move_is_justified(news_client, sym, side)
            if justified:
                log.info(f"SKIP  {sym} {raw:+.1f}% but {justified}")
                skip_news.add(sym)
                db.event("skip", now, sym, side, reason=justified, day_move=raw, market_move=market_move,
                         name_bias=bias, extended=extended, bias=bias_now)
                continue

        # add exactly one slice per scan, so a gap straight to -8% still gets averaged in over a few minutes
        dollars = strategy.slice_dollars(name_budget, have)
        if dollars > buying_power:
            log.warning(f"SKIP  {sym} slice {have + 1} ${dollars:.0f}: only ${buying_power:.0f} buying power left")
            continue
        cap = strategy.exposure_blocks(long_value, short_value, dollars, side, equity)
        if cap:
            log.info(f"SKIP  {sym} slice {have + 1} ${dollars:.0f}: {cap} exposure cap "
                     f"(long ${long_value:,.0f} short ${short_value:,.0f})")
            continue
        tp = strategy.take_profit_pct(price, prev_close)
        log.info(f"{side.upper():5} {sym} {raw:+.1f}% on the day, {move:+.1f}% vs {config.MARKET_SYMBOL or 'nothing'} "
                 f"({config.MARKET_SYMBOL or 'index'} {market_move:+.1f}%)  level {have + 1}/{strategy.ladder_levels()} "
                 f"step {step}%  budget ${name_budget:.0f}{f' (bias x{bias:.2g})' if bias != 1 else ''}"
                 f"{f'  news {lean:+.2f}: {lean_reason}' if lean else ''}  "
                 f"tp ~{tp:.1f}%  stop at {strategy.stop_move_pct(step):.1f}%")
        if broker.add_slice(sym, side, dollars, price, have + 1, name_budget, extended):
            db.event("entry", now, sym, side, have + 1, dollars, price, day_move=raw, market_move=market_move,
                     name_bias=bias, extended=extended, bias=bias_now)
            today.slices[sym] += 1
            today.first_entry.setdefault(sym, now)
            placed = True
            buying_power -= dollars
            if side == "long":
                long_value += dollars
            else:
                short_value += dollars
            if sym not in held:
                held[sym] = None  # placeholder so the cap counts it until Alpaca reports the fill

    log.info(f"equity ${equity:,.0f}  cash ${acct.cash:,.0f}  buying power ${buying_power:,.0f}  open {len(held)}  "
             f"long ${long_value:,.0f} short ${short_value:,.0f}")
    return placed


def run(broker: Broker, once: bool) -> None:
    key, secret = os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"]
    news_client = NewsClient(key, secret)
    if config.USE_CLAUDE_FOR_NEWS or config.BIAS_METER or config.NEWS_LEAN:
        import news as news_mod
        client = news_mod.claude_client()
        if client is not None:
            try:
                client.models.list(limit=1)
                log.info(f"Claude key OK ({config.CLAUDE_MODEL}): news veto, bias meter and news lean active")
            except Exception as e:                       # a dead key must be loud: all three Claude features silently degrade
                log.error(f"Claude key REJECTED ({str(e)[:120]}): news veto falls back to keywords only, "
                          f"bias meter keeps config.BIAS, news leans stay 0. Replace ANTHROPIC_API_KEY.")

    def fresh_day() -> TodayActivity:
        try:
            return broker.today_activity()  # survives restarts
        except Exception as e:
            log.warning(f"Could not read today's orders ({e}); starting with an empty day")
            return TodayActivity(slices=Counter(), exited=set(), first_entry={})

    today = fresh_day()
    skip_news: set[str] = set()   # names whose move was explained by news; reset daily
    current_day: date = datetime.now(ET).date()
    day: TradingDay | None = broker.trading_day(current_day)
    earnings.refresh(SYMBOLS, current_day)
    db.init()
    books_closed: date | None = None
    if config.BIAS_METER:
        saved = db.last_bias_today(current_day)
        if saved:
            bias_meter.restore(*saved)
            log.info(f"Bias meter: today's last reading {saved[0]:+.2f} restored ({saved[1]})")
        log.info(f"Bias meter on: reads at {', '.join(config.BIAS_METER_TIMES)} ET, capped at +/-{config.BIAS_METER_MAX:g}")
    if config.NEWS_LEAN:
        saved = db.last_news_leans_today(current_day)
        if saved:
            news_lean.restore(*saved)
            tilted = news_lean.active()
            log.info(f"News lean: today's last reading restored, {len(tilted)} name(s) tilted"
                     + (": " + ", ".join(f"{s} {v[0]:+.2f}" for s, v in tilted.items()) if tilted else ""))
        log.info(f"News lean on: Claude reads each name's headlines at the same times, capped at +/-{config.NEWS_LEAN_MAX:g} "
                 f"(long x{1 + config.NEWS_LEAN_MAX:g} / short x{1 - config.NEWS_LEAN_MAX:g} at most)")

    hours = (f"{config.PRE_MARKET_HOURS_BEFORE_OPEN:g}h before the open to {config.AFTER_HOURS_HOURS_AFTER_CLOSE:g}h after the close"
             if config.EXTENDED_HOURS else "regular hours only")
    log.info(f"RISK {config.RISK}: {config.PER_NAME_PCT_OF_EQUITY:g}% of equity per name, "
             f"max {config.MAX_OPEN_POSITIONS} names, daily stop {config.MAX_DAILY_LOSS_PCT:g}%"
             f"{' (closes everything)' if config.DAILY_LOSS_FLATTEN else ''}.  BIAS {config.BIAS:+g}{' (fallback; meter sets it)' if config.BIAS_METER else ''}"
             f" ({'longs only' if config.BIAS >= 1 else 'shorts only' if config.BIAS <= -1 else 'neutral' if config.BIAS == 0 else 'tilted'})")
    log.info(f"Started. {len(SYMBOLS)} names, {strategy.ladder_levels()} ladder levels, "
             f"shorts {'on' if config.SHORTS_ENABLED else 'off'}, moves vs {config.MARKET_SYMBOL or 'nothing'}, "
             f"{hours}, {config.DATA_FEED} feed{' [DRY RUN]' if broker.dry_run else ''}")
    risk = {k: getattr(config, k) for k in ("MAX_DAILY_LOSS_PCT", "MAX_POSITION_LOSS_PCT", "MAX_GROSS_EXPOSURE_PCT",
                                            "MAX_NET_EXPOSURE_PCT", "STALE_POSITION_MINUTES") if getattr(config, k) is not None}
    log.info(f"Risk limits: {risk or 'none'}")
    tilted = {s: f"long x{n.long:g} short x{n.short:g}" for s, n in WATCHLIST.items() if (n.long, n.short) != (1.0, 1.0)}
    if tilted:
        log.info(f"Name biases: {tilted}")
    if config.MARKET_BIAS_MANUAL:
        log.info(f"Manual tape bias: {config.MARKET_BIAS_MANUAL} all day")
    elif config.MARKET_BIAS_SYMBOL:
        log.info(f"Tape bias: {config.MARKET_BIAS_SYMBOL} beyond +/-{config.MARKET_BIAS_THRESHOLD_PCT:g}% -> "
                 f"against-the-tape budget x{config.MARKET_BIAS_AGAINST:g}, with it x{config.MARKET_BIAS_WITH:g}")
    if today.slices or today.exited:
        log.info(f"Already today: slices {dict(today.slices)}, exited {sorted(today.exited)}")

    def sleep_until(start: datetime, now: datetime, what: str) -> None:
        wait = (start - now).total_seconds()
        log.info(f"Market closed. {what} {start.astimezone(ET):%Y-%m-%d %H:%M %Z} (in {wait/3600:.1f}h)")
        if not once:
            time.sleep(min(wait + 5, 1800))

    while True:
        wait = config.CHECK_EVERY_SECONDS
        try:
            now = broker.now()
            et_date = now.astimezone(ET).date()

            if et_date != current_day:   # new New York day: reset
                current_day = et_date
                day = broker.trading_day(current_day)
                today = fresh_day()
                skip_news = set()
                earnings.refresh(SYMBOLS, current_day)

            if day is None or now >= day.end:
                if day is not None and books_closed != current_day:
                    close_the_books(broker, current_day)
                    books_closed = current_day
                if day is not None and broker.positions():
                    log.warning("Still holding positions after the day ended; they carry to the next session")
                nxt = broker.next_trading_day(current_day)
                sleep_until(nxt.start, now, "Next session starts")
                if once:
                    return
                continue
            if now < day.start:
                sleep_until(day.start, now, "Today's session starts")
                if once:
                    return
                continue

            extended = not day.in_regular(now)
            minutes_to_end = (day.end - now).total_seconds() / 60

            if minutes_to_end <= config.FLATTEN_MINUTES_BEFORE_CLOSE:
                pending, _ = broker.pending_orders(now)
                prices = broker.snapshots(SYMBOLS, current_day, now)
                left, closed = broker.flatten("end of day", prices, pending, extended)
                journal_exits(closed, "end_of_day", today, prices, 0.0, now, extended)
                if once:
                    return
                # retry every scan while limits are working; once flat, sleep past the end of the day
                time.sleep(wait if left else minutes_to_end * 60 + 60)
                continue

            if bias_meter.due(now):
                bias_meter.maybe_update(broker, news_client, SYMBOLS, now, journal=db.event)
            if news_lean.due(now):
                news_lean.maybe_update(news_client, SYMBOLS, now, journal=db.event, market_bias=bias_meter.current()[0])
            settling = day.minutes_since_session_start(now) < config.SKIP_FIRST_MINUTES
            if scan(broker, news_client, today, skip_news, now, extended, entries=not settling):
                wait = config.CHECK_AFTER_ENTRY_SECONDS   # a slice went in: come straight back for the next one

        except KeyboardInterrupt:
            raise
        except Exception as e:
            log.exception(f"loop error: {e}")

        if once:
            return
        time.sleep(wait)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="log decisions, place no orders")
    p.add_argument("--once", action="store_true", help="one scan then exit")
    args = p.parse_args()

    load_dotenv()
    key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
    if not key or not secret:
        sys.exit("Set ALPACA_API_KEY and ALPACA_SECRET_KEY (see .env.example)")

    broker = Broker(key, secret, dry_run=args.dry_run)
    try:
        run(broker, once=args.once)
    except KeyboardInterrupt:
        log.info("Stopped by user")


if __name__ == "__main__":
    main()
