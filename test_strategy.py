"""Sanity checks for the rule. Run: python test_strategy.py"""

from datetime import date, datetime
from types import SimpleNamespace

import config
import earnings
import strategy
from broker import limit_price
from news import keyword_hit, mentions
from sessions import ET, TradingDay


def test_ladder_counts_slices():
    # ladder: level 1 at 1 step, then every half step, 7 levels -> last at 4 steps
    assert strategy.ladder_levels() == 7
    assert strategy.ladder_depth_steps() == 4.0
    assert strategy.slices_wanted(price=99.0, prev_close=100.0, step_pct=2.0) == (None, 0)
    assert strategy.slices_wanted(price=98.0, prev_close=100.0, step_pct=2.0) == ("long", 1)   # exactly 1 step
    assert strategy.slices_wanted(price=97.1, prev_close=100.0, step_pct=2.0) == ("long", 1)   # 1.45 steps
    assert strategy.slices_wanted(price=97.0, prev_close=100.0, step_pct=2.0) == ("long", 2)   # 1.5 steps
    assert strategy.slices_wanted(price=95.1, prev_close=100.0, step_pct=2.0) == ("long", 3)   # 2.45 steps
    assert strategy.slices_wanted(price=92.0, prev_close=100.0, step_pct=2.0) == ("long", 7)   # 4 steps: full ladder
    assert strategy.slices_wanted(price=80.0, prev_close=100.0, step_pct=2.0) == ("long", 7)   # capped
    config.SHORTS_ENABLED = True
    assert strategy.slices_wanted(price=106.1, prev_close=100.0, step_pct=2.0) == ("short", 5)  # 3.05 steps
    config.SHORTS_ENABLED = False
    assert strategy.slices_wanted(price=106.1, prev_close=100.0, step_pct=2.0) == (None, 0)
    config.SHORTS_ENABLED = True


def test_slice_money():
    budget = 5000.0
    total = sum(strategy.slice_dollars(budget, i) for i in range(strategy.ladder_levels()))
    assert abs(total - budget) < 1e-6
    fr = config.TRANCHE_FRACTIONS
    assert fr == sorted(fr, reverse=True)                    # front-loaded: each slice no bigger than the last
    assert fr[0] >= 2 * fr[-1]                               # first slice at least twice the last


def test_take_profit_scales():
    # average entry 3% below yesterday's close -> target 0.9%
    assert abs(strategy.take_profit_pct(avg_entry=97.0, prev_close=100.0) - 0.9) < 1e-9
    # tiny discount -> floor
    assert strategy.take_profit_pct(avg_entry=99.5, prev_close=100.0) == config.MIN_TAKE_PROFIT_PCT


def test_exit_long_and_short():
    step = 2.0  # ladder to -8% (4 steps), stop one step past: -10%
    assert strategy.stop_move_pct(step) == 10.0
    # long, avg entry 96 (4% discount, tp 1.2%)
    assert strategy.exit_signal(price=97.2, prev_close=100.0, avg_entry=96.0, side="long", step_pct=step) == "take_profit"
    assert strategy.exit_signal(price=96.5, prev_close=100.0, avg_entry=96.0, side="long", step_pct=step) is None
    assert strategy.exit_signal(price=89.9, prev_close=100.0, avg_entry=96.0, side="long", step_pct=step) == "stop_loss"
    # short, avg entry 104
    assert strategy.exit_signal(price=102.7, prev_close=100.0, avg_entry=104.0, side="short", step_pct=step) == "take_profit"
    assert strategy.exit_signal(price=110.1, prev_close=100.0, avg_entry=104.0, side="short", step_pct=step) == "stop_loss"


def test_market_relative():
    # down 4.9% but QQQ is down 3%: only 1.9% excess, no trade at a 2% step
    assert strategy.slices_wanted(price=95.1, prev_close=100.0, step_pct=2.0, market_move_pct=-3.0) == (None, 0)
    # down 1% on a day QQQ is UP 1.5%: 2.5% excess weakness (1.25 steps) -> 1 slice long
    assert strategy.slices_wanted(price=99.0, prev_close=100.0, step_pct=2.0, market_move_pct=1.5) == ("long", 1)
    # up 1% while QQQ is down 3%: 4% excess strength (2 steps) -> 3 slices short
    assert strategy.slices_wanted(price=101.0, prev_close=100.0, step_pct=2.0, market_move_pct=-3.0) == ("short", 3)
    # stop fires on the worse of raw and excess: raw -10% stops even if the index fell with it
    assert strategy.exit_signal(price=89.9, prev_close=100.0, avg_entry=96.0, side="long", step_pct=2.0,
                                market_move_pct=-8.0) == "stop_loss"
    # raw -6% but index +4.5%: 10.5% excess weakness stops too
    assert strategy.exit_signal(price=94.0, prev_close=100.0, avg_entry=96.0, side="long", step_pct=2.0,
                                market_move_pct=4.5) == "stop_loss"
    # raw -6%, index -1%: 5% excess, inside the ladder, hold
    assert strategy.exit_signal(price=94.0, prev_close=100.0, avg_entry=96.0, side="long", step_pct=2.0,
                                market_move_pct=-1.0) is None


def test_earnings_blackout_days():
    days = earnings.expand([date(2026, 10, 15)])
    assert date(2026, 10, 15) in days and date(2026, 10, 16) in days   # report day and the day after
    assert date(2026, 10, 14) not in days and date(2026, 10, 17) not in days


def test_news_lean():
    from strategy import news_lean
    assert news_lean(0.0) == (1.0, 1.0)
    assert news_lean(0.5) == (1.5, 0.5)
    assert news_lean(-0.5) == (0.5, 1.5)
    assert news_lean(1.0, cap=0.5) == (1.5, 0.5)        # clamped
    assert news_lean(-2.0, cap=0.5) == (0.5, 1.5)
    long_mult, short_mult = news_lean(0.4, cap=0.5)
    assert abs(long_mult - 1.4) < 1e-9 and abs(short_mult - 0.6) < 1e-9


def test_news_keywords():
    assert keyword_hit(["Nvidia hit with antitrust lawsuit"], config.NEGATIVE_KEYWORDS)
    assert keyword_hit(["Nvidia unveils new chip"], config.NEGATIVE_KEYWORDS) is None
    assert keyword_hit(["Oracle beats estimates, raises guidance"], config.POSITIVE_KEYWORDS)
    # false positives that used to block trades
    assert keyword_hit(["Apple launches new Beats headphones"], config.POSITIVE_KEYWORDS) is None
    assert keyword_hit(["Tesla Dojo supercomputer update"], config.NEGATIVE_KEYWORDS) is None
    assert keyword_hit(["Nvidia hosts developer hackathon"], config.NEGATIVE_KEYWORDS) is None
    # day-one misfires: "sued" inside "pursued", and the acquirer of a small company
    scmp = "China's CXMT unveils 'key progress' on chip structure pursued by Samsung, SK Hynix"
    assert keyword_hit([scmp], config.NEGATIVE_KEYWORDS) is None
    assert keyword_hit(["Micron sued over memory patents"], config.NEGATIVE_KEYWORDS, "MU")
    assert keyword_hit(["Judge dismisses case against Micron"], config.NEGATIVE_KEYWORDS, "MU") is None
    assert keyword_hit(["New tariffs hit Micron"], config.NEGATIVE_KEYWORDS, "MU")          # word-start: tariff -> tariffs
    assert keyword_hit(["Palantir Agrees To Acquire AI-Powered Analytics Platform Loops"], config.POSITIVE_KEYWORDS, "PLTR") is None
    assert keyword_hit(["Palantir agrees to be acquired by Microsoft"], config.POSITIVE_KEYWORDS, "PLTR")
    # a headline about the company must actually name it for the keyword layer to count
    assert mentions("Micron shares fall after downgrade", "MU") and mentions("MU downgraded", "MU")
    assert not mentions("Samsung downgraded on memory glut", "MU")
    assert keyword_hit(["Samsung downgraded on memory glut"], config.NEGATIVE_KEYWORDS, "MU") is None
    assert not mentions("Armies of robots", "ARM")                                          # whole word only


def test_risk_limits():
    saved = (config.MAX_POSITION_LOSS_PCT, config.MAX_DAILY_LOSS_PCT, config.MAX_GROSS_EXPOSURE_PCT,
             config.MAX_NET_EXPOSURE_PCT, config.STALE_POSITION_MINUTES)
    # per-position max loss sits inside the ladder stop
    config.MAX_POSITION_LOSS_PCT = 3.0
    assert strategy.exit_signal(price=96.9, prev_close=100.0, avg_entry=100.0, side="long", step_pct=2.0) == "max_loss"
    assert strategy.exit_signal(price=103.1, prev_close=100.0, avg_entry=100.0, side="short", step_pct=2.0) == "max_loss"
    config.MAX_POSITION_LOSS_PCT = None
    assert strategy.exit_signal(price=96.9, prev_close=100.0, avg_entry=100.0, side="long", step_pct=2.0) is None
    # daily kill switch
    config.MAX_DAILY_LOSS_PCT = 3.0
    assert strategy.daily_loss_hit(97_000, 100_000) and not strategy.daily_loss_hit(97_100, 100_000)
    config.MAX_DAILY_LOSS_PCT = None
    assert not strategy.daily_loss_hit(50_000, 100_000)
    # exposure caps
    config.MAX_GROSS_EXPOSURE_PCT, config.MAX_NET_EXPOSURE_PCT = 250, 100
    assert strategy.exposure_blocks(100_000, 100_000, 60_000, "long", 100_000) == "gross"
    assert strategy.exposure_blocks(0, 95_000, 10_000, "short", 100_000) == "net"
    assert strategy.exposure_blocks(50_000, 95_000, 10_000, "long", 100_000) is None   # a long REDUCES net
    config.MAX_GROSS_EXPOSURE_PCT = config.MAX_NET_EXPOSURE_PCT = None
    assert strategy.exposure_blocks(0, 500_000, 10_000, "short", 100_000) is None
    # time stop
    config.STALE_POSITION_MINUTES, config.STALE_POSITION_MAX_SLICES = 120, 1
    assert strategy.is_stale(121, 1) and not strategy.is_stale(119, 1) and not strategy.is_stale(300, 2)
    config.STALE_POSITION_MINUTES = None
    assert not strategy.is_stale(999, 1)
    (config.MAX_POSITION_LOSS_PCT, config.MAX_DAILY_LOSS_PCT, config.MAX_GROSS_EXPOSURE_PCT,
     config.MAX_NET_EXPOSURE_PCT, config.STALE_POSITION_MINUTES) = saved


def test_trading_day_windows():
    cal = SimpleNamespace(open=datetime(2026, 10, 12, 9, 30), close=datetime(2026, 10, 12, 16, 0))
    day = TradingDay.from_calendar(cal)
    assert day.open.tzinfo is ET and day.close.hour == 16
    config.EXTENDED_HOURS, config.PRE_MARKET_HOURS_BEFORE_OPEN, config.AFTER_HOURS_HOURS_AFTER_CLOSE = True, 1.5, 1.0
    assert day.start == datetime(2026, 10, 12, 8, 0, tzinfo=ET)
    assert day.end == datetime(2026, 10, 12, 17, 0, tzinfo=ET)
    assert not day.in_regular(datetime(2026, 10, 12, 8, 30, tzinfo=ET))
    assert day.in_regular(datetime(2026, 10, 12, 12, 0, tzinfo=ET))
    assert not day.in_regular(datetime(2026, 10, 12, 16, 0, tzinfo=ET))      # the close itself is after-hours
    assert day.minutes_since_session_start(datetime(2026, 10, 12, 8, 3, tzinfo=ET)) == 3     # pre-market settle
    assert day.minutes_since_session_start(datetime(2026, 10, 12, 9, 32, tzinfo=ET)) == 2    # open settle
    assert day.minutes_since_session_start(datetime(2026, 10, 12, 16, 4, tzinfo=ET)) == 4    # after-hours settle
    assert day.minutes_since_session_start(datetime(2026, 10, 12, 12, 0, tzinfo=ET)) == 150
    # half day: 13:00 close, after-hours ends 14:00
    half = TradingDay.from_calendar(SimpleNamespace(open=datetime(2026, 11, 27, 9, 30), close=datetime(2026, 11, 27, 13, 0)))
    assert half.end == datetime(2026, 11, 27, 14, 0, tzinfo=ET)
    config.EXTENDED_HOURS = False
    assert day.start == day.open and day.end == day.close
    assert day.minutes_since_session_start(datetime(2026, 10, 12, 16, 4, tzinfo=ET)) == 394  # only the open counts
    config.EXTENDED_HOURS = True


def test_market_bias():
    config.MARKET_BIAS_THRESHOLD_PCT, config.MARKET_BIAS_AGAINST, config.MARKET_BIAS_WITH = 0.75, 0.5, 1.0
    assert strategy.market_bias(0.3) == (1.0, 1.0)            # quiet tape: no tilt
    assert strategy.market_bias(-0.74) == (1.0, 1.0)
    assert strategy.market_bias(1.2) == (1.0, 0.5)            # S&P up big: shorts at half
    assert strategy.market_bias(-0.75) == (0.5, 1.0)          # S&P down big: longs at half
    assert strategy.market_bias(1.2, manual="short") == (0.5, 1.0)   # manual overrides the index
    config.MARKET_BIAS_AGAINST = 0
    assert strategy.market_bias(2.0) == (1.0, 0)              # 0 = that side is not traded at all
    config.MARKET_BIAS_AGAINST = 0.5


def test_dials():
    assert strategy.direction_bias(0) == (1.0, 1.0)
    assert strategy.direction_bias(1) == (1.0, 0.0)           # longs only
    assert strategy.direction_bias(-1) == (0.0, 1.0)          # shorts only
    assert strategy.direction_bias(0.5) == (1.0, 0.5)         # shorts at half
    assert strategy.direction_bias(-0.25) == (0.75, 1.0)
    levels = config._RISK_LEVELS
    assert list(levels) == [1, 2, 3, 4, 5, 6]
    pcts, names, stops = zip(*levels.values())
    assert pcts == (5.0, 10.0, 20.0, 30.0, 40.0, 50.0)
    assert names == (4, 6, 6, 8, 10, 20)
    assert stops == (0.50, 0.95, 1.50, 1.95, 3.00, 5.00)
    assert pcts == tuple(sorted(pcts)) and names == tuple(sorted(names)) and stops == tuple(sorted(stops))
    assert config.PER_NAME_PCT_OF_EQUITY == levels[config.RISK][0]


def test_watchlist_biases():
    from watchlist import WATCHLIST, n
    assert all(v.step > 0 and v.long >= 0 and v.short >= 0 for v in WATCHLIST.values())
    assert n(2.0, short=0.5) == n(2.0, 1.0, 0.5)
    assert n(3.0, short=0).short == 0


def test_round_trips_from_fills():
    import db
    from datetime import timedelta, timezone
    t0 = datetime(2026, 10, 14, 13, 35, tzinfo=timezone.utc)
    Side = type("Side", (), {})
    def order(sym, side, qty, px, tag, minutes):
        o = SimpleNamespace(symbol=sym, filled_qty=str(qty), filled_avg_price=str(px), client_order_id=tag,
                            filled_at=t0 + timedelta(minutes=minutes))
        o.side = SimpleNamespace(value=side)
        return o
    fills = [
        order("NOW", "sell", 57, 141.30, "entry-NOW-1", 0),
        order("NOW", "sell", 45, 141.54, "entry-NOW-2", 2),
        order("NOW", "buy", 102, 140.10, "exit-NOW-1", 25),
        order("ORCL", "buy", 59, 135.99, "entry-ORCL-1", 0),      # still open
        order("AAPL", "buy", 10, 100.0, "entry-AAPL-1", 0),
        order("AAPL", "sell", 10, 101.0, "exit-AAPL-1", 5),
        order("AAPL", "buy", 10, 99.0, "entry-AAPL-2", 10),       # second round after re-arm
        order("AAPL", "sell", 10, 98.0, "exit-AAPL-2", 15),
    ]
    trips = {(t["symbol"], t["opened_at"]): t for t in db.round_trips(fills)}
    now_ = trips[("NOW", t0)]
    assert now_["side"] == "short" and now_["slices"] == 2 and now_["qty"] == 102
    assert abs(now_["avg_entry"] - (57 * 141.30 + 45 * 141.54) / 102) < 1e-9
    assert abs(now_["pnl"] - (now_["avg_entry"] - 140.10) * 102) < 1e-6 and now_["pnl"] > 0
    assert now_["held_min"] == 25
    orcl = trips[("ORCL", t0)]
    assert orcl["closed_at"] is None and orcl["pnl"] is None
    a1, a2 = trips[("AAPL", t0)], trips[("AAPL", t0 + timedelta(minutes=10))]
    assert abs(a1["pnl"] - 10.0) < 1e-9 and abs(a2["pnl"] + 10.0) < 1e-9


def test_bias_meter_schedule():
    import bias_meter
    from datetime import timezone
    config.BIAS_METER, config.BIAS_METER_TIMES = True, ["07:45", "11:30", "14:30"]
    bias_meter._last_run, bias_meter._value = None, None
    at = lambda h, m: datetime(2026, 10, 15, h, m, tzinfo=ET)
    assert not bias_meter.due(at(7, 30))                 # before the first slot
    assert bias_meter.due(at(7, 46))                     # first slot passed, never run
    bias_meter._last_run = at(7, 46)
    assert not bias_meter.due(at(9, 0))                  # done for that slot
    assert bias_meter.due(at(11, 31))                    # second slot
    bias_meter._last_run = at(11, 31)
    assert not bias_meter.due(at(14, 29)) and bias_meter.due(at(14, 30))
    # the dial: config.BIAS until a reading exists, then the reading
    config.BIAS = 0.3
    assert bias_meter.current() == (0.3, "manual")
    bias_meter.restore(-0.25, "test", at(11, 31))
    assert bias_meter.current() == (-0.25, "test")
    config.BIAS_METER = False
    assert bias_meter.current() == (0.3, "manual")       # meter off: the manual dial rules
    config.BIAS_METER, config.BIAS = True, 0.0
    bias_meter._last_run, bias_meter._value = None, None


def test_limit_prices_cross_the_spread():
    from alpaca.trading.enums import OrderSide
    config.EXTENDED_HOURS_LIMIT_SLIP_PCT = 0.3
    assert limit_price(100.0, OrderSide.BUY) == 100.3
    assert limit_price(100.0, OrderSide.SELL) == 99.7
    assert limit_price(335.99, OrderSide.BUY) == 337.0    # rounded to the cent


if __name__ == "__main__":
    test_ladder_counts_slices()
    test_slice_money()
    test_take_profit_scales()
    test_exit_long_and_short()
    test_market_relative()
    test_earnings_blackout_days()
    test_news_lean()
    test_news_keywords()
    test_risk_limits()
    test_trading_day_windows()
    test_limit_prices_cross_the_spread()
    test_round_trips_from_fills()
    test_bias_meter_schedule()
    test_market_bias()
    test_dials()
    test_watchlist_biases()
    print("all good")
