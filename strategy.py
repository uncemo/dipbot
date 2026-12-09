"""
The trading rule, kept separate from broker and data code so it is easy to
read, change and unit test.

Scaled-in mean reversion on a hand-picked watchlist, both directions:

  - a name is DOWN past ladder level k vs yesterday's close -> hold k slices (long)
  - a name is UP   past ladder level k                      -> hold k slices (short, if enabled)
    (levels start at LADDER_START_STEPS and come every LADDER_LEVEL_STEPS)
  - price recovers TAKE_PROFIT_FRACTION of our average discount -> take profit
  - price goes one step beyond the last ladder level              -> stop loss
  - a few minutes before the close                                -> flat

"Steps" are counted on the EXCESS move: the name's day move minus the index's
day move (config.MARKET_SYMBOL, QQQ by default). A stock down 3% on a day the
whole market is down 3% is not an overreaction. Pass market_move_pct=0.0 to
get the raw behaviour.

Pure functions only: numbers in, decisions out. No state, no API calls.
"""

import config


def pct_change(now: float, reference: float) -> float:
    """Percent move from reference to now. 95 vs 100 -> -5.0"""
    return (now / reference - 1.0) * 100.0


def excess_move(price: float, prev_close: float, market_move_pct: float = 0.0) -> float:
    """The name's day move minus the index's day move. This is what the ladder counts."""
    return pct_change(price, prev_close) - market_move_pct


def ladder_levels() -> int:
    return len(config.TRANCHE_FRACTIONS)


def level_steps(level: int) -> float:
    """How many steps down the level-th ladder level (1-based) sits."""
    return config.LADDER_START_STEPS + (level - 1) * config.LADDER_LEVEL_STEPS


def ladder_depth_steps() -> float:
    """Where the last level sits, in steps."""
    return level_steps(ladder_levels())


def slices_wanted(price: float, prev_close: float, step_pct: float,
                  market_move_pct: float = 0.0) -> tuple[str | None, int]:
    """
    How many ladder slices should we hold at this price?
    Returns (side, n). side is "long", "short" or None; n is 0..ladder_levels().

    With the ladder starting at 1 step and a level every half step:
      step 2%, price -2.9%              -> ("long", 1)     1.45 steps: past level 1 (1.0), not level 2 (1.5)
      step 2%, price -4.9%              -> ("long", 3)     2.45 steps: levels at 1.0, 1.5, 2.0
      step 2%, price +6.1%              -> ("short", 5)   if shorts enabled
      step 2%, price -1.0%              -> (None, 0)
      step 2%, price -4.9%, QQQ -3.0%   -> (None, 0)      only 1.9% excess
    """
    move = excess_move(price, prev_close, market_move_pct)
    steps = abs(move) / step_pct
    if steps + 1e-9 < config.LADDER_START_STEPS:
        return None, 0
    n = 1 + int((steps - config.LADDER_START_STEPS + 1e-9) // config.LADDER_LEVEL_STEPS)
    n = min(n, ladder_levels())
    if n == 0:
        return None, 0
    if move < 0:
        return "long", n
    if config.SHORTS_ENABLED:
        return "short", n
    return None, 0


def direction_bias(bias: float) -> tuple[float, float]:
    """
    The BIAS dial, -1..+1, as (long multiplier, short multiplier).
    +1 -> (1, 0) longs only; -1 -> (0, 1) shorts only; +0.5 -> (1, 0.5).
    """
    bias = max(-1.0, min(1.0, bias))
    return 1.0 + min(bias, 0.0), 1.0 - max(bias, 0.0)


def news_lean(lean: float, cap: float = 1.0) -> tuple[float, float]:
    """
    A name's news lean, -1..+1, as (long multiplier, short multiplier).
    Good news (+0.5) -> (1.5, 0.5): buy its dips bigger, short its spikes smaller. Bad news the reverse.
    Clamped to +/- cap first, so a cap of 0.5 keeps every multiplier between 0.5 and 1.5.
    """
    lean = max(-cap, min(cap, lean))
    return 1.0 + lean, 1.0 - lean


def market_bias(index_move_pct: float, manual: str | None = None) -> tuple[float, float]:
    """
    (long multiplier, short multiplier) for the day's tape.
    S&P up more than the threshold -> shorts fight the tape, longs go with it.
    Down more than the threshold -> the reverse. In between -> (1, 1).
    manual="long"/"short" overrides the index read.
    """
    against, with_ = config.MARKET_BIAS_AGAINST, config.MARKET_BIAS_WITH
    tape = manual
    if tape is None:
        if index_move_pct >= config.MARKET_BIAS_THRESHOLD_PCT:
            tape = "long"
        elif index_move_pct <= -config.MARKET_BIAS_THRESHOLD_PCT:
            tape = "short"
    if tape == "long":
        return with_, against
    if tape == "short":
        return against, with_
    return 1.0, 1.0


def slice_dollars(budget: float, slice_index: int) -> float:
    """Dollars for the slice_index-th slice (0-based) of a per-name budget."""
    return budget * config.TRANCHE_FRACTIONS[slice_index]


def take_profit_pct(avg_entry: float, prev_close: float) -> float:
    """
    Target gain from the average entry, as a fraction of how far that average
    sits from yesterday's close. Same formula for longs and shorts.
    Measured on our own P&L, so it stays absolute (not market-relative).
    """
    discount = abs(pct_change(avg_entry, prev_close))
    return max(discount * config.TAKE_PROFIT_FRACTION, config.MIN_TAKE_PROFIT_PCT)


def stop_move_pct(step_pct: float) -> float:
    """Day move (absolute %) at which we give up: STOP_STEPS_BEYOND_LADDER past the last ladder level."""
    return step_pct * (ladder_depth_steps() + config.STOP_STEPS_BEYOND_LADDER)


def exit_signal(price: float, prev_close: float, avg_entry: float, side: str, step_pct: float,
                market_move_pct: float = 0.0) -> str | None:
    """
    Should we close an open position?
    Returns "take_profit", "stop_loss", or None to keep holding.

    The stop fires on whichever is worse: the excess move (the name kept
    diverging from the index past the ladder) or the raw day move (the whole
    market is falling and we are losing real money regardless of why).
    """
    gain = pct_change(price, avg_entry)
    raw_move = pct_change(price, prev_close)
    rel_move = raw_move - market_move_pct
    if side == "short":
        gain, raw_move, rel_move = -gain, -raw_move, -rel_move

    if gain >= take_profit_pct(avg_entry, prev_close):
        return "take_profit"
    if min(raw_move, rel_move) <= -stop_move_pct(step_pct):
        return "stop_loss"
    if config.MAX_POSITION_LOSS_PCT is not None and gain <= -config.MAX_POSITION_LOSS_PCT:
        return "max_loss"
    return None


def daily_loss_hit(equity: float, day_start_equity: float) -> bool:
    """Has the day's drawdown reached MAX_DAILY_LOSS_PCT? Then no new slices today."""
    if config.MAX_DAILY_LOSS_PCT is None or day_start_equity <= 0:
        return False
    return pct_change(equity, day_start_equity) <= -config.MAX_DAILY_LOSS_PCT


def exposure_blocks(long_value: float, short_value: float, add_dollars: float, side: str, equity: float) -> str | None:
    """
    Would adding this slice breach a gross or net exposure cap? Values are
    positive dollars. Returns "gross"/"net" or None.
    """
    if side == "long":
        long_value += add_dollars
    else:
        short_value += add_dollars
    if config.MAX_GROSS_EXPOSURE_PCT is not None and (long_value + short_value) > equity * config.MAX_GROSS_EXPOSURE_PCT / 100:
        return "gross"
    if config.MAX_NET_EXPOSURE_PCT is not None and abs(long_value - short_value) > equity * config.MAX_NET_EXPOSURE_PCT / 100:
        return "net"
    return None


def is_stale(minutes_open: float, slices: int) -> bool:
    """A position that never got going: still shallow after STALE_POSITION_MINUTES."""
    if config.STALE_POSITION_MINUTES is None:
        return False
    return slices <= config.STALE_POSITION_MAX_SLICES and minutes_open >= config.STALE_POSITION_MINUTES
