"""
Read the trade journal.

  python report.py                 today
  python report.py 2026-10-13      one day
  python report.py all             every day on record, plus totals
  python report.py sync 2026-10-13 (re)build that day's trades from Alpaca's fills, then show it

Needs DATABASE_URL (on Railway: `railway ssh --service dipbot -- python report.py`).
"""

import os
import sys
from datetime import date, datetime

from dotenv import load_dotenv

import db
from sessions import ET


def show_day(cur, day: date) -> None:
    cur.execute("select symbol, side, slices, cost, avg_entry, exit_price, pnl, pnl_pct, reason, opened_at, closed_at, "
                "held_min, risk, bias from trades where day=%s order by opened_at", (day,))
    rows = cur.fetchall()
    print(f"\n{day}  ({len(rows)} round trips)")
    if not rows:
        return
    print(f"{'name':5} {'side':5} {'sl':>2} {'money in':>9} {'avg':>8} {'exit':>8} {'pnl':>8} {'pct':>7}  {'reason':11} {'in':5} {'out':5} {'held':>5}  risk bias")
    total = 0.0
    for sym, side, sl, cost, avg, px, pnl, pct, reason, t0, t1, held, risk, bias in rows:
        total += float(pnl or 0)
        print(f"{sym:5} {side:5} {sl:>2} {float(cost):>9,.0f} {float(avg):>8.2f} {float(px) if px else 0:>8.2f} "
              f"{float(pnl) if pnl is not None else 0:>+8.2f} {float(pct) if pct is not None else 0:>+6.2f}%  "
              f"{(reason or '-'):11} {t0.astimezone(ET):%H:%M} {t1.astimezone(ET).strftime('%H:%M') if t1 else 'open ':5} "
              f"{float(held) if held else 0:>5.0f}  {risk if risk is not None else '-':>4} {f'{float(bias):+.1f}' if bias is not None else '-'}")
    print(f"{'':5} {'':5} {'':>2} {'':>9} {'':>8} {'total':>8} {total:>+8.2f}")
    cur.execute("select start_equity, end_equity, pnl_pct, trades, wins from days where day=%s", (day,))
    d = cur.fetchone()
    if d and float(d[0]) > 0:
        print(f"equity {float(d[0]):,.0f} -> {float(d[1]):,.0f}  ({float(d[2]):+.2f}%)  wins {d[4]}/{d[3]}")
    elif d:
        print(f"wins {d[4]}/{d[3]}  (backfilled from Alpaca: no equity record, no reasons or dials for this day)")
    cur.execute("select count(*), count(distinct symbol) from events where day=%s and kind='skip'", (day,))
    n, names = cur.fetchone()
    if n:
        cur.execute("select symbol, side, reason from events where day=%s and kind='skip' order by ts", (day,))
        print(f"skipped {names} name(s):")
        for sym, side, reason in cur.fetchall():
            print(f"  {sym:5} {side:5} {reason[:100]}")
    cur.execute("select max(ts) from events where day=%s and kind='news_lean' and symbol is not null", (day,))
    last = cur.fetchone()[0]
    if last:
        cur.execute("select symbol, name_bias, reason from events where day=%s and kind='news_lean' and ts=%s "
                    "order by abs(name_bias) desc", (day, last))
        rows = cur.fetchall()
        print(f"news leans at {last.astimezone(ET):%H:%M} ({len(rows)} name(s) tilted):")
        for sym, lean, reason in rows:
            print(f"  {sym:5} {float(lean):+.2f}  {(reason or '')[:100]}")


def main() -> None:
    load_dotenv()
    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL not set. On Railway: railway ssh --service dipbot -- python report.py")
    import psycopg
    args = sys.argv[1:]
    today = datetime.now(ET).date()

    if args and args[0] == "sync":
        day = date.fromisoformat(args[1]) if len(args) > 1 else today
        from broker import Broker
        broker = Broker(os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"])
        db.init()
        fills = broker.fills(day)
        n = db.sync_trades(day, fills)
        trips = [t for t in db.round_trips(fills) if t["closed_at"] is not None]
        if trips:
            # the day's row: start equity is only known from Alpaca for today, so use the trips' sum for older days
            pnl = sum(t["pnl"] for t in trips)
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c, c.cursor() as cur:
                cur.execute("select start_equity from days where day=%s", (day,))
                row = cur.fetchone()
            if day == today:
                a = broker.account()
                db.upsert_day(day, a.day_start_equity, a.equity, len(trips), sum(1 for t in trips if t["pnl"] > 0))
            elif row is None:
                db.upsert_day(day, 0, pnl, len(trips), sum(1 for t in trips if t["pnl"] > 0))
        print(f"synced {n} round trip(s) for {day}")
        args = [day.isoformat()]

    with psycopg.connect(os.environ["DATABASE_URL"]) as conn, conn.cursor() as cur:
        if args and args[0] == "all":
            cur.execute("select distinct day from trades order by day")
            days = [r[0] for r in cur.fetchall()]
            for d in days:
                show_day(cur, d)
            cur.execute("select count(*), sum(pnl), sum(case when pnl > 0 then 1 else 0 end), avg(pnl_pct), avg(held_min) from trades where closed_at is not null")
            n, pnl, wins, avg_pct, avg_held = cur.fetchone()
            if n:
                print(f"\nALL: {n} trades, {wins} winners ({wins / n:.0%}), total {float(pnl):+,.2f}, "
                      f"avg {float(avg_pct):+.2f}% per trade, avg hold {float(avg_held):.0f} min")
                cur.execute("select reason, count(*), sum(pnl) from trades where closed_at is not null group by reason order by 2 desc")
                for reason, c, p in cur.fetchall():
                    print(f"  {(reason or '-'):12} {c:>3}  {float(p):+,.2f}")
        else:
            show_day(cur, date.fromisoformat(args[0]) if args and args[0] != "today" else today)


if __name__ == "__main__":
    main()
