"""Sanity checks for the rule. Run: python test_strategy.py"""

from datetime import date

import config
import earnings
import strategy
from news import keyword_hit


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
    assert fr[:-1] == sorted(fr[:-1])                       # rising until the last one
    assert abs(fr[-1] - 0.75 * max(fr)) < 1e-9             # last slice 25% smaller than the biggest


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


def test_news_keywords():
    assert keyword_hit(["Nvidia hit with antitrust lawsuit"], config.NEGATIVE_KEYWORDS)
    assert keyword_hit(["Nvidia unveils new chip"], config.NEGATIVE_KEYWORDS) is None
    assert keyword_hit(["Oracle beats estimates, raises guidance"], config.POSITIVE_KEYWORDS)
    # false positives that used to block trades
    assert keyword_hit(["Apple launches new Beats headphones"], config.POSITIVE_KEYWORDS) is None
    assert keyword_hit(["Tesla Dojo supercomputer update"], config.NEGATIVE_KEYWORDS) is None
    assert keyword_hit(["Nvidia hosts developer hackathon"], config.NEGATIVE_KEYWORDS) is None


if __name__ == "__main__":
    test_ladder_counts_slices()
    test_slice_money()
    test_take_profit_scales()
    test_exit_long_and_short()
    test_market_relative()
    test_earnings_blackout_days()
    test_news_keywords()
    print("all good")
