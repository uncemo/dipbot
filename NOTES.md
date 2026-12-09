# Project notes

Engineering log: what was decided, what broke, what changed. Newest entries at
the bottom. The README explains how the bot works; this file explains why it
looks the way it does.

## The idea

A simple, autonomous bot that trades a fixed watchlist of US tech stocks on
Alpaca paper. No quant algorithms. The rule is mean reversion on moves that
look like overreactions: buy sharp dips, short sharp spikes, exit on a partial
reversal or a stop, never hold overnight. The judgement lives in the watchlist
(names the owner would be happy to hold anyway); the bot does the mechanical
part.

## Decisions

- Broker: Alpaca paper (free data, free news feed, free trading API).
- Hosting: Railway, as a worker from the Dockerfile. Positions are read back
  from Alpaca on every loop, so redeploys lose nothing.
- Watchlist: ~20 names, each with its own step size because 4% on CoreWeave is
  normal and 4% on Microsoft is an event.
- Scaling in, not one shot: first slice at 1 step down, more every half step
  after that. Steps are small (1.5% for the giants, 4% for the wild ones) so
  buying starts early.
- Take profit: price recovers 30% of the average entry's gap to yesterday's
  close. Stop: one step beyond the last ladder level.
- Short side on by default (paper allows it). On a real account shorting needs
  margin.
- News filter: keywords first, then Claude reads the headlines if the keywords
  found nothing. Checked before the first slice only. Bad news blocks a long,
  good news blocks a short.
- One round per name per day, flatten before the session ends.

## Log

### 9 Oct 2026

- Paper keys verified: account active, $100k, shorting enabled, flat.
- Fixed: position cap used `break` and starved add-ons for held names; news
  fetch read a `.news` attribute that alpaca-py does not have, so the filter
  had silently never worked; shorts on names above ~$750/share never fired
  (now at least one whole share); `ONE_ROUND_PER_SYMBOL_PER_DAY = False` did
  nothing (slices now reset on exit, also when rebuilt after a restart).
- Added: moves measured in excess of QQQ (`MARKET_SYMBOL`); earnings blackout
  from Yahoo via yfinance (`earnings.py`), report day + next day; tighter
  keyword lists (Beats headphones, Dojo and hackathons no longer count as news);
  `.dockerignore`.
- Dry-run scan against live data worked end to end.

### 10 Oct

- Deployed on Railway. Scan every 15 s. Claude news check wired up (only when
  keywords find nothing). Ladder refined to 7 slices: first at 1 step, then
  every half step. Stop still one full step past the last level. Budget 10% of
  equity per name. Rescan 2 s after a slice goes in so the ladder fills fast.

### 12 Oct

- Pre- and after-market trading. The day is now a New York calendar day from
  `sessions.py` (UTC dates flip at 19:00 ET in winter, mid after-hours).
  Yesterday's close comes from daily bars by date, because the snapshot's
  `previous_daily_bar` points two sessions back before the open.
  Extended-hours quotes on IEX are often one-sided (bid 78.61 / ask 0.00), so
  a price is only used if a trade or a sane two-sided quote is under 2 min
  old. Outside regular hours orders are marketable limits (`extended_hours`),
  unfilled ones cancelled after 60 s and the ladder recounted from Alpaca.
  Default day 8:00-17:00 ET (IEX hours); SIP would allow 4:00-20:00.
- Gotcha: a paper account can carry `suspend_trade=True`, which rejects every
  order with "new orders are rejected by user request". Clear it in the Alpaca
  dashboard or via the account configuration API.
- First live morning: 30 slices and 5 take-profits in the first hour. The
  first slice was only 8% of the budget and felt thin, so the tranches were
  front-loaded to 20/16/15/14/13/12/10.
- Biases. Watchlist entries are `n(step, long=, short=)` budget multipliers
  per side. S&P tape bias from SPY's day move: beyond 0.75% the
  against-the-tape side gets x0.5 (`MARKET_BIAS_AGAINST`), manual override
  `MARKET_BIAS_MANUAL`.
- Day one closed +0.51%, 10 round trips, 8 winners.
- News filter fixes: keywords match at word starts ("sued" was firing on
  "pursued" in a Samsung/CXMT story tagged MU) and only on headlines that name
  the company (ALIASES in watchlist.py); "to acquire" dropped from the good-news
  list (it blocked a CRM short because Salesforce bought a small company);
  Claude is told the acquirer of a small company is not a cause. Risk section
  in config: daily loss kill switch, per-position max loss, gross/net exposure
  caps, time stop for stale one-slice positions.

### 14 Oct

- Bad day, -1.53%. CRWV/NBIS pre-market longs stopped late because the
  5-minute settle window after each session open froze the whole scan, exits
  included. Fixed: only entries wait now, exits run from the first bell.
- Incident: a tighter daily stop with auto-flatten was deployed mid-session
  while five positions were open; it tripped immediately and closed all five at
  a loss. Since the Railway deploy is `git push`, pushing is a live action.
  Rule from now on: nothing that acts on open positions or changes order
  behaviour gets pushed during the session without an explicit go.
- Replaced the knob pile with two dials: RISK 1-6 (per-name 5/10/20/30/40/50%,
  max names 4/6/6/8/10/20, daily stop 0.5/0.95/1.5/1.95/3/5%) and BIAS -1..+1.
- Postgres journal added on Railway: events as they happen, trades rebuilt
  from real fills at end of day, `report.py` to read it.
- Bias meter (`bias_meter.py`). Three readings a day from Claude on SPY/QQQ
  5d/20d trend, watchlist breadth and market headlines, capped +/-0.75,
  journaled as kind='bias', restored from the journal after a restart. First
  live reading was -0.25 ("QQQ down 2.1% over 5 days ... lean only mildly
  short"). It exposed a cache bug: `prev_closes` cached only the first symbol
  set of the day; now merges per symbol.

### 15-16 Oct

- Pre-market bug: QQQ trades thinly on IEX before the open, so its last print
  was often older than the 2-minute freshness limit and the scan fell back to
  raw moves, buying names that were only tracking the index (six entries on
  the 15th, one of which qualified against the real QQQ move). The index now
  accepts a print up to 15 min old; with no index price at all the scan runs
  exits only.
- Watchlist: CRM and NOW dropped after both lost as shorts on the 15th; ASML,
  QCOM, INTC, MRVL added. RISK set to 2 for the long paper run.

### 9 Dec 2026

- Repo made public after a secrets audit (nothing sensitive was ever
  committed; `.env` and `trades.log` are ignored). Notes rewritten as this log.
- New paper account: $1M equity, 2x margin (the old one had 4x). With 2x, RISK
  4 is the last level whose full ladders fit; higher levels run out of buying
  power before names, which the per-slice buying-power check handles.
- Watchlist reshuffled: Anthropic (ANT, listed 19 Nov, ~6% average daily move,
  step 4) and SpaceX (SPCX, ~3%, step 3) in; CoreWeave, ASML, Oracle,
  Qualcomm, Shopify, Snowflake out. 18 names.
- News lean (`news_lean.py`): until now Claude only vetoed. On the bias-meter
  schedule it now also reads each name's own headlines and returns a lean per
  name, capped +/-0.5, applied as long x(1+lean), short x(1-lean) on top of the
  market bias and the watchlist tilt. One Claude call per reading for the whole
  list. Journaled as kind='news_lean', restored after a restart, shown by
  `report.py`.
- Found while testing it: the Anthropic key in use was being rejected (401), so
  the veto had been running on keywords only and the bias meter on its
  fallback. The bot now checks the key at startup and logs an ERROR if it is
  dead, instead of one warning per failed call.

## Going live, if ever

- Prop-firm funded accounts that allow bots are almost all futures or FX, and
  several ban autonomous bots or running from a server. Not a fit for a US
  stock bot.
- Realistic path: an Alpaca margin account once paper results justify it.
  Under $25k the pattern day trader rule allows 3 day trades per 5 business
  days; above $25k, unlimited. Shorting needs margin regardless.
- NQ (Nasdaq 100 futures) is a possible later adaptation: same tech exposure
  in one instrument, no PDT rule. Parked.

## Costs

Alpaca free. Railway a few dollars a month. Claude calls are cents per day.
