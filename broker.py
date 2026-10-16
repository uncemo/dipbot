"""
Thin wrapper around Alpaca so the main loop reads like plain English.

Everything here is stateless on purpose: positions, entry prices and today's
fills are always read back from Alpaca, never remembered in Python. That means
a Railway redeploy (which restarts the process) loses nothing. The only cache
is yesterday's closes (one bars call a day) and the last quote seen per name,
which exists only to price extended-hours limit orders.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from alpaca.common.exceptions import APIError
from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockSnapshotRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, OrderStatus, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetCalendarRequest, GetOrdersRequest, LimitOrderRequest, MarketOrderRequest

import config
from sessions import ET, TradingDay

log = logging.getLogger("bot.broker")


@dataclass
class Position:
    symbol: str
    side: str          # "long" or "short"
    qty: float         # always positive
    avg_entry: float
    market_value: float  # always positive dollars


@dataclass
class Account:
    equity: float
    cash: float
    buying_power: float   # what Alpaca will let us spend right now
    day_start_equity: float   # Alpaca's last_equity: equity at the previous close


@dataclass
class TodayActivity:
    slices: Counter      # symbol -> number of entry fills today
    exited: set          # symbols that had a position closed today
    first_entry: dict    # symbol -> when the current round's first slice filled (for the time stop)
    halted: bool = False  # daily loss limit hit: no new slices today


def limit_price(ref: float, side: OrderSide) -> float:
    """A marketable limit: a little through the reference price so it fills, rounded to the cent."""
    slip = config.EXTENDED_HOURS_LIMIT_SLIP_PCT / 100
    px = ref * (1 + slip) if side == OrderSide.BUY else ref * (1 - slip)
    return round(px, 2)


class Broker:
    def __init__(self, key: str, secret: str, dry_run: bool = False):
        self.trading = TradingClient(key, secret, paper=True)  # paper=True is deliberate
        self.data = StockHistoricalDataClient(key, secret)
        self.dry_run = dry_run
        self._prev_close: dict[str, float] = {}
        self._prev_close_day: date | None = None
        self.book: dict[str, tuple[float, float]] = {}   # symbol -> (bid, ask) from the last snapshot, if two-sided
        self.last_trade: dict[str, float] = {}           # symbol -> last trade at any age, for a forced flatten
        self.feed = DataFeed(config.DATA_FEED)

    # ---------- time and calendar ----------

    def now(self) -> datetime:
        """Alpaca's clock, so a wrong container clock cannot move the session."""
        return self.trading.get_clock().timestamp

    def trading_day(self, d: date) -> TradingDay | None:
        """Today's session boundaries, or None on a weekend or holiday."""
        rows = self.trading.get_calendar(GetCalendarRequest(start=d, end=d))
        return TradingDay.from_calendar(rows[0]) if rows else None

    def next_trading_day(self, after: date) -> TradingDay:
        rows = self.trading.get_calendar(GetCalendarRequest(start=after + timedelta(days=1), end=after + timedelta(days=10)))
        return TradingDay.from_calendar(rows[0])

    # ---------- prices ----------

    def prev_closes(self, symbols: list[str], today: date) -> dict[str, float]:
        """
        Yesterday's regular-session close per name, from daily bars, by date.
        The snapshot's previous_daily_bar cannot be trusted for this: before the
        open it still points two sessions back. Cached per day; symbols not yet
        seen today are fetched and merged, so different callers can share it.
        """
        if self._prev_close_day != today:
            self._prev_close, self._prev_close_day = {}, today
        missing = [s for s in symbols if s not in self._prev_close]
        if missing:
            start = datetime.combine(today - timedelta(days=10), datetime.min.time(), tzinfo=ET)
            bars = self.data.get_stock_bars(StockBarsRequest(symbol_or_symbols=missing, timeframe=TimeFrame.Day,
                                                             start=start, feed=self.feed))
            none = []
            for sym in missing:
                before = [b for b in bars.data.get(sym, []) if b.timestamp.astimezone(ET).date() < today]
                if before:
                    self._prev_close[sym] = float(max(before, key=lambda b: b.timestamp).close)
                else:
                    none.append(sym)
            if none:
                log.warning(f"no previous close for {', '.join(none)}; skipping them today")
        return self._prev_close

    def snapshots(self, symbols: list[str], today: date, now: datetime) -> dict[str, tuple[float, float]]:
        """
        One call for the whole watchlist. Returns {symbol: (price, prev_close)}
        for every name with a FRESH price: the last trade if recent, else the
        mid of a recent, sane two-sided quote. Outside the hours IEX actually
        trades, that leaves names out, which is the point: no stale prices.
        """
        prev = self.prev_closes(symbols, today)
        snaps = self.data.get_stock_snapshot(StockSnapshotRequest(symbol_or_symbols=symbols, feed=self.feed))
        out = {}
        self.book = {}
        for sym, s in snaps.items():
            if sym not in prev:
                continue
            # the index is only a yardstick, never traded, so an older print is better than none
            max_age = timedelta(seconds=config.MARKET_PRICE_MAX_AGE_SECONDS if sym == config.MARKET_SYMBOL
                                else config.MAX_PRICE_AGE_SECONDS)
            q = s.latest_quote
            quote_ok = (q is not None and q.bid_price > 0 and q.ask_price >= q.bid_price
                        and (q.ask_price - q.bid_price) / q.bid_price * 100 <= config.MAX_SPREAD_PCT)
            if quote_ok and now - q.timestamp <= max_age:
                self.book[sym] = (float(q.bid_price), float(q.ask_price))
            t = s.latest_trade
            if t is not None:
                self.last_trade[sym] = float(t.price)
            if t is not None and now - t.timestamp <= max_age:
                out[sym] = (float(t.price), prev[sym])
            elif sym in self.book:
                bid, ask = self.book[sym]
                out[sym] = ((bid + ask) / 2, prev[sym])
        return out

    # ---------- account state (always from Alpaca) ----------

    def positions(self) -> dict[str, Position]:
        out = {}
        for p in self.trading.get_all_positions():
            qty = float(p.qty)
            out[p.symbol] = Position(
                symbol=p.symbol,
                side="short" if qty < 0 else "long",
                qty=abs(qty),
                avg_entry=float(p.avg_entry_price),
                market_value=abs(float(p.market_value)),
            )
        return out

    def today_activity(self) -> TodayActivity:
        """
        Rebuild today's state from Alpaca's order history, so a restart knows
        how many ladder slices are already in and which names are done for the day.
        Entry orders carry client_order_id "entry-...", exits "exit-...".
        Slices count entries since the LAST exit, so a re-armed ladder (see
        config.ONE_ROUND_PER_SYMBOL_PER_DAY) starts from slice 1 again.
        A day is a New York day: with after-hours trading the UTC date flips mid-session.
        """
        start_of_day = datetime.now(ET).replace(hour=0, minute=0, second=0, microsecond=0)
        req = GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=start_of_day, limit=500)
        filled = [o for o in self.trading.get_orders(req) if o.filled_at is not None]
        slices, exited, first = Counter(), set(), {}
        for o in sorted(filled, key=lambda o: o.filled_at):
            tag = (o.client_order_id or "")
            if tag.startswith("entry-"):
                slices[o.symbol] += 1
                first.setdefault(o.symbol, o.filled_at)
            elif tag.startswith("exit-"):
                exited.add(o.symbol)
                slices[o.symbol] = 0
                first.pop(o.symbol, None)
        return TodayActivity(slices=slices, exited=exited, first_entry=first)

    def account(self) -> Account:
        a = self.trading.get_account()
        return Account(float(a.equity), float(a.cash), float(a.buying_power), float(a.last_equity))

    def pending_orders(self, now: datetime) -> tuple[set[str], int]:
        """
        (symbols with a working order, number of stale orders cancelled).
        Limit orders in thin extended-hours tape may sit unfilled: ones older
        than STALE_ORDER_SECONDS are cancelled here, and the caller recounts
        today's slices. Market orders fill at once, so in regular hours this is
        nearly always empty.
        """
        open_orders = self.trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=100))
        pending, cancelled = set(), 0
        for o in open_orders:
            age = (now - o.submitted_at).total_seconds()
            if o.status == OrderStatus.PENDING_CANCEL:
                pending.add(o.symbol)       # cancel already asked for; Alpaca takes a few seconds to confirm
            elif age > config.STALE_ORDER_SECONDS:
                log.info(f"CANCEL {o.symbol} {o.side.value} limit unfilled after {age:.0f}s ({o.client_order_id})")
                try:
                    self.trading.cancel_order_by_id(o.id)
                    cancelled += 1
                except APIError as e:
                    log.warning(f"{o.symbol}: cancel failed: {e}")
                    pending.add(o.symbol)
            else:
                pending.add(o.symbol)
        return pending, cancelled

    # ---------- orders ----------

    @staticmethod
    def _tag(prefix: str, symbol: str) -> str:
        return f"{prefix}-{symbol}-{datetime.now(timezone.utc):%H%M%S%f}"

    def _submit(self, symbol: str, side: OrderSide, tag: str, price: float, extended: bool,
                qty: float | None = None, notional: float | None = None) -> None:
        """Market order in regular hours; outside them Alpaca only takes limits, so a marketable limit."""
        common = dict(symbol=symbol, side=side, time_in_force=TimeInForce.DAY, client_order_id=tag,
                      qty=qty, notional=notional)
        if not extended:
            self.trading.submit_order(MarketOrderRequest(**common))
            return
        bid, ask = self.book.get(symbol, (price, price))
        ref = ask if side == OrderSide.BUY else bid
        self.trading.submit_order(LimitOrderRequest(**common, limit_price=limit_price(ref, side), extended_hours=True))

    def add_slice(self, symbol: str, side: str, dollars: float, price: float, slice_no: int,
                  max_dollars: float, extended: bool = False) -> bool:
        """
        Add one ladder slice. Longs use a dollar amount (fractional shares).
        Shorts must be whole shares on Alpaca, so we round to the nearest share
        (at least one, so expensive names like META or NOW still work); returns
        False only if a single share costs more than the whole per-name budget.
        """
        how = " (limit, extended hours)" if extended else ""
        if side == "long":
            log.info(f"BUY   {symbol} slice {slice_no} ${dollars:.0f} @ {price:.2f}{how}")
            if not self.dry_run:
                self._submit(symbol, OrderSide.BUY, self._tag("entry", symbol), price, extended, notional=round(dollars, 2))
            return True

        if price > max_dollars:
            log.info(f"SKIP  {symbol} short slice {slice_no}: one share ({price:.2f}) exceeds the ${max_dollars:.0f} budget")
            return False
        qty = max(1, round(dollars / price))
        log.info(f"SHORT {symbol} slice {slice_no} {qty} sh @ {price:.2f} (~${qty * price:.0f}){how}")
        if not self.dry_run:
            self._submit(symbol, OrderSide.SELL, self._tag("entry", symbol), price, extended, qty=qty)
        return True

    def exit(self, symbol: str, reason: str, price: float, extended: bool = False):
        """Close a position, long or short, with an exit tag so restarts can see it."""
        log.info(f"CLOSE {symbol} ({reason}){' (limit, extended hours)' if extended else ''}")
        if self.dry_run:
            return
        try:
            pos = self.trading.get_open_position(symbol)
            qty = abs(float(pos.qty))
            side = OrderSide.SELL if float(pos.qty) > 0 else OrderSide.BUY
            self._submit(symbol, side, self._tag("exit", symbol), price, extended, qty=qty)
        except APIError as e:
            log.warning(f"{symbol}: close failed: {e}")

    def fills(self, day: date):
        """All filled orders for a New York day, for the trade journal."""
        start = datetime.combine(day, datetime.min.time(), tzinfo=ET)
        req = GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=start, limit=500)
        return [o for o in self.trading.get_orders(req) if o.filled_at is not None
                and o.filled_at.astimezone(ET).date() == day]

    def flatten(self, reason: str, prices: dict[str, tuple[float, float]], pending: set[str],
                extended: bool = False) -> tuple[int, list[tuple[Position, float]]]:
        """
        Close every open position that has no working exit order. Returns how
        many are still open (so the caller keeps retrying until the day ends)
        and the (position, price) pairs it just sent exits for.
        """
        held = self.positions()
        if not held:
            return 0, []
        closed = []
        todo = [s for s in held if s not in pending]
        if todo:
            log.info(f"Flattening {len(todo)} position(s): {reason}")
        for sym in todo:
            if sym in prices:
                price = prices[sym][0]
            else:
                # no fresh print: a market order does not care, a limit falls back to the last trade seen
                price = self.last_trade.get(sym, held[sym].avg_entry)
                if extended:
                    log.warning(f"{sym}: no fresh price; closing with a limit off the last trade {price:.2f}")
            self.exit(sym, reason, price, extended)
            closed.append((held[sym], price))
        return len(held), closed
