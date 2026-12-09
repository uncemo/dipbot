"""
Trade journal in Postgres (Railway). Optional: no DATABASE_URL, no journal.

Three tables:
  events  every decision as it happens: entry, exit, skip, halt. Carries the
          context Alpaca never sees: why, the day move, QQQ, RISK, BIAS.
  trades  one row per round trip with REAL fill prices, rebuilt from Alpaca's
          fills at the end of the day (and by report.py), joined to events for
          the exit reason and the dials at the time.
  days    one row per trading day: start/end equity, trades, wins, dials.

Every write is best effort: a database problem is logged and never stops the
trading loop.
"""

import logging
import os
from collections import defaultdict
from datetime import date, datetime

import config

log = logging.getLogger("bot.db")

_conn = None
_disabled = False

SCHEMA = """
create table if not exists events (
    id          bigserial primary key,
    ts          timestamptz not null,
    day         date not null,
    symbol      text,
    kind        text not null,          -- entry | exit | skip | halt
    side        text,                   -- long | short
    slice_no    int,
    dollars     numeric,
    price       numeric,
    reason      text,
    day_move    numeric,                -- name's move vs yesterday's close, %
    market_move numeric,                -- QQQ's, %
    risk        int,
    bias        numeric,
    name_bias   numeric,                -- effective multiplier on the budget for this side
    extended    boolean
);
create index if not exists events_day on events (day, symbol);

create table if not exists trades (
    id          bigserial primary key,
    day         date not null,
    symbol      text not null,
    side        text not null,
    slices      int,
    qty         numeric,
    cost        numeric,
    avg_entry   numeric,
    exit_price  numeric,
    pnl         numeric,
    pnl_pct     numeric,
    reason      text,
    opened_at   timestamptz not null,
    closed_at   timestamptz,
    held_min    numeric,
    risk        int,
    bias        numeric,
    unique (symbol, opened_at)
);

create table if not exists days (
    day          date primary key,
    start_equity numeric,
    end_equity   numeric,
    pnl          numeric,
    pnl_pct      numeric,
    trades       int,
    wins         int,
    risk         int,
    bias         numeric
);
"""


def enabled() -> bool:
    return bool(os.environ.get("DATABASE_URL")) and not _disabled


def _connect():
    global _conn, _disabled
    if _conn is not None and not _conn.closed:
        return _conn
    try:
        import psycopg
    except ImportError:
        _disabled = True
        log.warning("psycopg not installed; trade journal off")
        return None
    try:
        _conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10)
        return _conn
    except Exception as e:
        log.warning(f"journal: cannot connect ({e}); will retry next write")
        _conn = None
        return None


def _run(sql: str, params=()) -> bool:
    if not enabled():
        return False
    conn = _connect()
    if conn is None:
        return False
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        return True
    except Exception as e:
        log.warning(f"journal write failed ({e})")
        try:
            conn.close()
        except Exception:
            pass
        return False


def init() -> None:
    if not os.environ.get("DATABASE_URL"):
        log.info("No DATABASE_URL: trade journal off")
        return
    if _run(SCHEMA):
        log.info("Trade journal: Postgres connected")


# ---------- live events ----------

def event(kind: str, ts: datetime, symbol: str | None = None, side: str | None = None, slice_no: int | None = None,
          dollars: float | None = None, price: float | None = None, reason: str | None = None,
          day_move: float | None = None, market_move: float | None = None, name_bias: float | None = None,
          extended: bool | None = None, day: date | None = None, bias: float | None = None) -> None:
    from sessions import ET
    if bias is None:
        bias = config.BIAS
    _run(
        "insert into events (ts, day, symbol, kind, side, slice_no, dollars, price, reason, day_move, market_move, "
        "risk, bias, name_bias, extended) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (ts, day or ts.astimezone(ET).date(), symbol, kind, side, slice_no, dollars, price, reason, day_move,
         market_move, config.RISK, bias, name_bias, extended),
    )


def last_bias_today(day: date):
    """(bias, reason, ts) of today's latest meter reading, or None. Lets a restart keep the reading."""
    if not enabled():
        return None
    conn = _connect()
    if conn is None:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("select bias, reason, ts from events where day=%s and kind='bias' order by ts desc limit 1", (day,))
            row = cur.fetchone()
            return (float(row[0]), row[1] or "", row[2]) if row else None
    except Exception as e:
        log.warning(f"journal read failed ({e})")
        return None


def last_news_leans_today(day: date) -> tuple[dict, datetime] | None:
    """{symbol: (lean, reason)} from today's latest news-lean reading plus its time, or None."""
    if not enabled():
        return None
    conn = _connect()
    if conn is None:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("select max(ts) from events where day=%s and kind='news_lean'", (day,))
            row = cur.fetchone()
            if not row or row[0] is None:
                return None
            at = row[0]
            cur.execute("select symbol, name_bias, reason from events where day=%s and kind='news_lean' and ts=%s "
                        "and symbol is not null", (day, at))
            return {r[0]: (float(r[1] or 0), r[2] or "") for r in cur.fetchall()}, at
    except Exception as e:
        log.warning(f"journal read failed ({e})")
        return None


# ---------- end of day: real fills from Alpaca ----------

def round_trips(filled_orders) -> list[dict]:
    """
    Group a day's filled orders (entry-/exit- tagged) into round trips with
    real fill prices. Pure: used by the bot and by report.py.
    """
    by = defaultdict(list)
    for o in sorted(filled_orders, key=lambda o: o.filled_at):
        by[o.symbol].append(o)
    out = []
    for sym, orders in by.items():
        cur = []
        for o in orders:
            cur.append(o)
            if (o.client_order_id or "").startswith("exit-"):
                out.append(_trip(sym, cur))
                cur = []
        if cur:
            out.append(_trip(sym, cur))
    return [t for t in out if t]


def _trip(sym: str, orders) -> dict | None:
    entries = [o for o in orders if (o.client_order_id or "").startswith("entry-")]
    exits = [o for o in orders if (o.client_order_id or "").startswith("exit-")]
    if not entries:
        return None
    side = "short" if entries[0].side.value == "sell" else "long"
    qty = sum(float(o.filled_qty) for o in entries)
    cost = sum(float(o.filled_qty) * float(o.filled_avg_price) for o in entries)
    avg = cost / qty if qty else 0.0
    t = dict(symbol=sym, side=side, slices=len(entries), qty=qty, cost=cost, avg_entry=avg,
             opened_at=entries[0].filled_at, closed_at=None, exit_price=None, pnl=None, pnl_pct=None, held_min=None)
    if exits:
        px = float(exits[-1].filled_avg_price)
        pnl = (px - avg) * qty * (1 if side == "long" else -1)
        t.update(closed_at=exits[-1].filled_at, exit_price=px, pnl=pnl, pnl_pct=pnl / cost * 100 if cost else 0.0,
                 held_min=(exits[-1].filled_at - entries[0].filled_at).total_seconds() / 60)
    return t


def sync_trades(day: date, filled_orders) -> int:
    """Upsert the day's round trips from Alpaca fills, pulling reason and dials from events. Returns rows written."""
    if not enabled():
        return 0
    conn = _connect()
    if conn is None:
        return 0
    n = 0
    try:
        with conn.cursor() as cur:
            for t in round_trips(filled_orders):
                reason = risk = bias = None
                if t["closed_at"] is not None:
                    cur.execute("select reason, risk, bias from events where day=%s and symbol=%s and kind='exit' "
                                "and ts <= %s + interval '2 minutes' order by ts desc limit 1",
                                (day, t["symbol"], t["closed_at"]))
                    row = cur.fetchone()
                    if row:
                        reason, risk, bias = row
                if risk is None:
                    cur.execute("select risk, bias from events where day=%s and symbol=%s and kind='entry' "
                                "order by ts limit 1", (day, t["symbol"]))
                    row = cur.fetchone()
                    if row:
                        risk, bias = row
                cur.execute(
                    "insert into trades (day, symbol, side, slices, qty, cost, avg_entry, exit_price, pnl, pnl_pct, "
                    "reason, opened_at, closed_at, held_min, risk, bias) "
                    "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                    "on conflict (symbol, opened_at) do update set slices=excluded.slices, qty=excluded.qty, "
                    "cost=excluded.cost, avg_entry=excluded.avg_entry, exit_price=excluded.exit_price, pnl=excluded.pnl, "
                    "pnl_pct=excluded.pnl_pct, reason=coalesce(excluded.reason, trades.reason), closed_at=excluded.closed_at, "
                    "held_min=excluded.held_min, risk=coalesce(excluded.risk, trades.risk), bias=coalesce(excluded.bias, trades.bias)",
                    (day, t["symbol"], t["side"], t["slices"], t["qty"], t["cost"], t["avg_entry"], t["exit_price"],
                     t["pnl"], t["pnl_pct"], reason, t["opened_at"], t["closed_at"], t["held_min"], risk, bias),
                )
                n += 1
    except Exception as e:
        log.warning(f"journal: trade sync failed ({e})")
    return n


def upsert_day(day: date, start_equity: float, end_equity: float, trades: int, wins: int) -> None:
    pnl = end_equity - start_equity
    _run(
        "insert into days (day, start_equity, end_equity, pnl, pnl_pct, trades, wins, risk, bias) "
        "values (%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (day) do update set end_equity=excluded.end_equity, "
        "pnl=excluded.pnl, pnl_pct=excluded.pnl_pct, trades=excluded.trades, wins=excluded.wins, "
        "risk=excluded.risk, bias=excluded.bias",
        (day, start_equity, end_equity, pnl, pnl / start_equity * 100 if start_equity else 0.0, trades, wins,
         config.RISK, config.BIAS),
    )
