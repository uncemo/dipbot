"""
Thin wrapper around Alpaca so the main loop reads like plain English.

Everything here is stateless on purpose: positions, entry prices and today's
fills are always read back from Alpaca, never remembered in Python. That means
a Railway redeploy (which restarts the process) loses nothing.
"""

import logging
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from alpaca.common.exceptions import APIError
from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockSnapshotRequest
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOrdersRequest, MarketOrderRequest

log = logging.getLogger("bot.broker")


@dataclass
class Position:
    symbol: str
    side: str          # "long" or "short"
    qty: float         # always positive
    avg_entry: float


@dataclass
class TodayActivity:
    slices: Counter      # symbol -> number of entry fills today
    exited: set          # symbols that had a position closed today


class Broker:
    def __init__(self, key: str, secret: str, dry_run: bool = False):
        self.trading = TradingClient(key, secret, paper=True)  # paper=True is deliberate
        self.data = StockHistoricalDataClient(key, secret)
        self.dry_run = dry_run

    # ---------- market status ----------

    def clock(self):
        """Alpaca's clock: .timestamp, .is_open, .next_open, .next_close (tz-aware)."""
        return self.trading.get_clock()

    # ---------- prices ----------

    def snapshots(self, symbols: list[str]) -> dict[str, tuple[float, float]]:
        """One call for the whole watchlist. Returns {symbol: (last_price, prev_close)}."""
        req = StockSnapshotRequest(symbol_or_symbols=symbols, feed=DataFeed.IEX)
        snaps = self.data.get_stock_snapshot(req)
        out = {}
        for sym, s in snaps.items():
            if s.latest_trade is None or s.previous_daily_bar is None:
                continue
            out[sym] = (float(s.latest_trade.price), float(s.previous_daily_bar.close))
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
            )
        return out

    def today_activity(self) -> TodayActivity:
        """
        Rebuild today's state from Alpaca's order history, so a restart knows
        how many ladder slices are already in and which names are done for the day.
        Entry orders carry client_order_id "entry-...", exits "exit-...".
        Slices count entries since the LAST exit, so a re-armed ladder (see
        config.ONE_ROUND_PER_SYMBOL_PER_DAY) starts from slice 1 again.
        """
        start_of_day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        req = GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=start_of_day, limit=500)
        filled = [o for o in self.trading.get_orders(req) if o.filled_at is not None]
        slices, exited = Counter(), set()
        for o in sorted(filled, key=lambda o: o.filled_at):
            tag = (o.client_order_id or "")
            if tag.startswith("entry-"):
                slices[o.symbol] += 1
            elif tag.startswith("exit-"):
                exited.add(o.symbol)
                slices[o.symbol] = 0
        return TodayActivity(slices=slices, exited=exited)

    def equity(self) -> tuple[float, float, float]:
        """(equity, cash, buying_power). Buying power is what Alpaca will let us spend right now."""
        a = self.trading.get_account()
        return float(a.equity), float(a.cash), float(a.buying_power)

    # ---------- orders ----------

    @staticmethod
    def _tag(prefix: str, symbol: str) -> str:
        return f"{prefix}-{symbol}-{datetime.now(timezone.utc):%H%M%S%f}"

    def add_slice(self, symbol: str, side: str, dollars: float, price: float, slice_no: int,
                  max_dollars: float) -> bool:
        """
        Add one ladder slice. Longs use a dollar amount (fractional shares).
        Shorts must be whole shares on Alpaca, so we round to the nearest share
        (at least one, so expensive names like META or NOW still work); returns
        False only if a single share costs more than the whole per-name budget.
        """
        if side == "long":
            log.info(f"BUY   {symbol} slice {slice_no} ${dollars:.0f} @ {price:.2f}")
            if not self.dry_run:
                self.trading.submit_order(MarketOrderRequest(
                    symbol=symbol, notional=round(dollars, 2),
                    side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
                    client_order_id=self._tag("entry", symbol),
                ))
            return True

        if price > max_dollars:
            log.info(f"SKIP  {symbol} short slice {slice_no}: one share ({price:.2f}) exceeds the ${max_dollars:.0f} budget")
            return False
        qty = max(1, round(dollars / price))
        log.info(f"SHORT {symbol} slice {slice_no} {qty} sh @ {price:.2f} (~${qty * price:.0f})")
        if not self.dry_run:
            self.trading.submit_order(MarketOrderRequest(
                symbol=symbol, qty=qty,
                side=OrderSide.SELL, time_in_force=TimeInForce.DAY,
                client_order_id=self._tag("entry", symbol),
            ))
        return True

    def exit(self, symbol: str, reason: str):
        """Close a position, long or short, with an exit tag so restarts can see it."""
        log.info(f"CLOSE {symbol} ({reason})")
        if self.dry_run:
            return
        try:
            pos = self.trading.get_open_position(symbol)
            qty = abs(float(pos.qty))
            side = OrderSide.SELL if float(pos.qty) > 0 else OrderSide.BUY
            self.trading.submit_order(MarketOrderRequest(
                symbol=symbol, qty=qty, side=side, time_in_force=TimeInForce.DAY,
                client_order_id=self._tag("exit", symbol),
            ))
        except APIError as e:
            log.warning(f"{symbol}: close failed: {e}")

    def flatten(self, reason: str):
        """Close every open position. Used before the bell."""
        held = self.positions()
        if not held:
            return
        log.info(f"Flattening {len(held)} position(s): {reason}")
        for sym in held:
            self.exit(sym, reason)
