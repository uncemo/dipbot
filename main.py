"""
Dip bot: fades sharp intraday moves in a hand-picked tech watchlist by scaling
in. Buys dips in slices as they deepen, shorts spikes the same way (optional),
exits on a partial reversal or a stop, and is always flat before the close.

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
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from alpaca.data.historical.news import NewsClient

import config
import earnings
import strategy
from broker import Broker, TodayActivity
from news import move_is_justified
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
QUOTE_SYMBOLS = SYMBOLS + ([config.MARKET_SYMBOL] if config.MARKET_SYMBOL else [])


def scan(broker: Broker, news_client: NewsClient, today: TodayActivity, skip_news: set[str]) -> bool:
    """
    One pass over the watchlist: manage open positions, then add or open slices.
    Returns True if a slice was placed, so the loop can come straight back for the next one.
    """
    held = broker.positions()
    prices = broker.snapshots(QUOTE_SYMBOLS)
    equity, cash, buying_power = broker.equity()
    budget = equity * config.LEVERAGE * config.BUDGET_FRACTION_OF_EQUITY
    placed = False

    # index move of the day; everything below is measured in excess of it
    market_move = 0.0
    if config.MARKET_SYMBOL:
        if config.MARKET_SYMBOL in prices:
            market_move = strategy.pct_change(*prices[config.MARKET_SYMBOL])
        else:
            log.warning(f"no quote for {config.MARKET_SYMBOL}; using raw moves this scan")

    # 1. exits first, so a stop never waits behind a new entry
    for sym, pos in list(held.items()):
        if sym not in prices or sym not in WATCHLIST:
            continue
        price, prev_close = prices[sym]
        reason = strategy.exit_signal(price, prev_close, pos.avg_entry, pos.side, WATCHLIST[sym], market_move)
        if reason:
            pnl = strategy.pct_change(price, pos.avg_entry) * (-1 if pos.side == "short" else 1)
            broker.exit(sym, f"{reason} {pnl:+.2f}% on avg entry {pos.avg_entry:.2f}")
            held.pop(sym)
            today.exited.add(sym)
            today.slices[sym] = 0

    # 2. entries and add-ons
    today_date = datetime.now(timezone.utc).date()
    for sym, step in WATCHLIST.items():
        if sym not in prices or sym in skip_news:
            continue
        if config.ONE_ROUND_PER_SYMBOL_PER_DAY and sym in today.exited:
            continue

        price, prev_close = prices[sym]
        side, wanted = strategy.slices_wanted(price, prev_close, step, market_move)
        have = today.slices[sym]
        if side is None or wanted <= have:
            continue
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
                continue
            justified = move_is_justified(news_client, sym, side)
            if justified:
                log.info(f"SKIP  {sym} {raw:+.1f}% but {justified}")
                skip_news.add(sym)
                continue

        # add exactly one slice per scan, so a gap straight to -8% still gets averaged in over a few minutes
        dollars = strategy.slice_dollars(budget, have)
        if dollars > buying_power:
            log.warning(f"SKIP  {sym} slice {have + 1} ${dollars:.0f}: only ${buying_power:.0f} buying power left")
            continue
        tp = strategy.take_profit_pct(price, prev_close)
        log.info(f"{side.upper():5} {sym} {raw:+.1f}% on the day, {move:+.1f}% vs {config.MARKET_SYMBOL or 'nothing'} "
                 f"({config.MARKET_SYMBOL or 'index'} {market_move:+.1f}%)  level {have + 1}/{strategy.ladder_levels()} "
                 f"step {step}%  budget ${budget:.0f}  tp ~{tp:.1f}%  stop at {strategy.stop_move_pct(step):.1f}%")
        if broker.add_slice(sym, side, dollars, price, have + 1, budget):
            today.slices[sym] += 1
            placed = True
            buying_power -= dollars
            if sym not in held:
                held[sym] = None  # placeholder so the cap counts it until Alpaca reports the fill

    log.info(f"equity ${equity:,.0f}  cash ${cash:,.0f}  buying power ${buying_power:,.0f}  open {len(held)}")
    return placed


def run(broker: Broker, once: bool) -> None:
    key, secret = os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"]
    news_client = NewsClient(key, secret)

    def fresh_day() -> TodayActivity:
        try:
            return broker.today_activity()  # survives restarts
        except Exception as e:
            log.warning(f"Could not read today's orders ({e}); starting with an empty day")
            return TodayActivity(slices=Counter(), exited=set())

    today = fresh_day()
    skip_news: set[str] = set()   # names whose move was explained by news; reset daily
    current_day = datetime.now(timezone.utc).date()
    earnings.refresh(SYMBOLS, current_day)

    log.info(f"Started. {len(SYMBOLS)} names, {strategy.ladder_levels()} ladder levels, "
             f"budget {config.BUDGET_FRACTION_OF_EQUITY:.0%} of equity x {config.LEVERAGE:g} leverage per name, "
             f"shorts {'on' if config.SHORTS_ENABLED else 'off'}, moves vs {config.MARKET_SYMBOL or 'nothing'}"
             f"{' [DRY RUN]' if broker.dry_run else ''}")
    if today.slices or today.exited:
        log.info(f"Already today: slices {dict(today.slices)}, exited {sorted(today.exited)}")

    while True:
        wait = config.CHECK_EVERY_SECONDS
        try:
            clock = broker.clock()
            now = clock.timestamp

            if now.date() != current_day:   # new day: reset
                current_day = now.date()
                today = fresh_day()
                skip_news = set()
                earnings.refresh(SYMBOLS, datetime.now(timezone.utc).date())

            if not clock.is_open:
                wait = (clock.next_open - now).total_seconds()
                log.info(f"Market closed. Next open {clock.next_open:%Y-%m-%d %H:%M %Z} (in {wait/3600:.1f}h)")
                if once:
                    return
                time.sleep(min(wait + 5, 1800))
                continue

            minutes_to_close = (clock.next_close - now).total_seconds() / 60
            # normal session is 9:30 to 16:00 ET, so open = close - 6h30 (half days just skip nothing)
            minutes_since_open = (now - (clock.next_close - timedelta(hours=6, minutes=30))).total_seconds() / 60

            if minutes_to_close <= config.FLATTEN_MINUTES_BEFORE_CLOSE:
                broker.flatten("end of day")
                if once:
                    return
                time.sleep(minutes_to_close * 60 + 60)
                continue

            if minutes_since_open < config.SKIP_FIRST_MINUTES:
                log.info("Just opened, waiting for prices to settle")
            elif scan(broker, news_client, today, skip_news):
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
