# Project notes (9 Oct 2026)

Summary of what was decided so far, so the next session can pick up from here.

## The idea

A simple, autonomous bot that trades a fixed watchlist of US tech stocks on
Alpaca paper. No quant algorithms. The rule is mean reversion on moves that
look like overreactions: buy sharp dips, short sharp spikes, exit on a partial
reversal or a stop, never hold overnight. The judgement lives in the watchlist
(names Doruk would be happy to hold anyway); the bot does the mechanical part.

## Decisions

- Broker: Alpaca paper (free data, free news feed, free trading API).
- Hosting: Railway, as a worker from the Dockerfile. Positions are read back
  from Alpaca on every loop, so redeploys lose nothing.
- Watchlist: 20 names, each with its own step size because 4% on CoreWeave is
  normal and 4% on Microsoft is an event. Netflix and Uber removed, Nebius
  (NBIS) and CoreWeave (CRWV) added.
- Scaling in, not one shot: first slice at 1 step down, more at 2, 3, 4 steps.
  Slices are 15 / 25 / 30 / 30 of a per-name budget, and the budget is 5% of
  account equity. Steps are small (1.5% for the giants, 4% for the wild ones)
  so buying starts early.
- Take profit: price recovers 30% of the average entry's gap to yesterday's
  close. Stop: one step beyond the last ladder level.
- Short side on by default (paper allows it). On a real account shorting needs
  margin.
- News filter: keyword based for now, checked before the first slice only.
  Bad news blocks a long, good news blocks a short. Claude hook left as a
  stub, off by default.
- One round per name per day, max 6 open, flatten at 3:50pm ET.

## Session 2 (9 Oct 2026, evening)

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
- Dry-run scan against live data worked end to end. Next session: Oct 12 open.
- 10 Oct: deployed on Railway (project balanced-playfulness, service dipbot).
  Scan every 15 s. Claude news check wired up (Opus 5.5, only when keywords
  find nothing). Ladder refined to 7 slices: first at 1 step, then every half
  step; slices 8/10/13/16/18/20/15 % of budget, last one 25% smaller than the
  biggest. Stop still one full step past the last level. Budget raised to
  10% of equity per name (max 6 names = 60% deployed, no margin needed).
  Rescan 2 s after a slice goes in.
- 12 Oct: LEVERAGE = 4 (paper, to see results faster): $40k per name, 6 names
  = 240% of equity at full ladders. Buying power checked before each slice.

- 12 Oct, later: pre- and after-market trading. The day is now a New York
  calendar day from `sessions.py` (UTC dates flip at 19:00 ET in winter, mid
  after-hours). Yesterday's close comes from daily bars by date, because the
  snapshot's `previous_daily_bar` points two sessions back before the open.
  Extended-hours quotes on IEX are often one-sided (bid 78.61 / ask 0.00), so
  a price is only used if a trade or a sane two-sided quote is under 2 min
  old. Outside regular hours orders are marketable limits (`extended_hours`),
  unfilled ones cancelled after 60 s and the ladder recounted from Alpaca.
  Default day 8:00-17:00 ET (IEX hours); SIP would allow 4:00-20:00.
  Found the paper account had `suspend_trade=True` (every order rejected with
  "new orders are rejected by user request"); Doruk to clear it in the Alpaca
  dashboard or via the account configuration API.

- 12 Oct, first live morning: 30 slices and 5 take-profits in the first
  hour, +0.38%. Volume felt thin because the first slice was only 8% of the
  budget. Tranches front-loaded to 20/16/15/14/13/12/10 and the cap raised to
  8 open names (320% of equity at full ladders, inside 4x). Re-arming after an
  exit (ONE_ROUND_PER_SYMBOL_PER_DAY = False) discussed, left on for now.

- 12 Oct, afternoon: biases. Watchlist entries are now `n(step, long=, short=)`
  budget multipliers per side (all 1.0 until Doruk tilts them). S&P tape bias
  from SPY's day move: beyond 0.75% the against-the-tape side gets x0.5
  (`MARKET_BIAS_AGAINST`), manual override `MARKET_BIAS_MANUAL`. First META
  short of the live run went to slice 4 against a +4% spike, no stop (stop is
  +10%); Doruk chose to let it play out rather than touch the bot.

- 12 Oct, evening: day one closed +$506 (0.51%), 10 round trips, 8 winners.
  News filter fixes: keywords now match at word starts ("sued" was firing on
  "pursued" in a Samsung/CXMT story tagged MU) and only on headlines that name
  the company (ALIASES in watchlist.py); "to acquire" dropped from the good-news
  list (it blocked a CRM short because Salesforce bought a small company), Claude
  told the acquirer of a small company is not a cause. Risk section in config:
  daily loss kill switch (3%, on), per-position max loss, gross/net exposure
  caps, time stop for stale one-slice positions (all off until wanted).

- 14 Oct: bad day, -1.53%. CRWV/NBIS pre-market longs stopped late because
  the settle window froze exits (fixed: only entries wait now). Then I
  deployed a 1% daily stop with auto-flatten without waiting for Doruk's go
  and it closed five positions at 11:36; he was rightly angry. Rule from now:
  nothing that acts on live positions gets pushed without an explicit yes.
  Replaced the knob pile with two dials: RISK 1-6 (per-name 5/10/20/30/40/50%,
  max names 4/6/6/8/10/20, daily stop 0.5/0.95/1.5/1.95/3/5%) and BIAS -1..+1.
  Running RISK 2, BIAS 0. Postgres journal added on Railway (service
  "Postgres", DATABASE_URL referenced into dipbot): events live, trades from
  real fills at end of day, report.py to read it.

- 14 Oct, later: bias meter (`bias_meter.py`). Three readings a day from
  Claude on SPY/QQQ 5d/20d trend, watchlist breadth and market headlines,
  capped +/-0.75, journaled as kind='bias', restored from the journal after a
  restart. First live probe at 12:40 ET read -0.25 ("QQQ down 2.1% over 5
  days ... Hormuz ship sinking adds risk ... lean only mildly short").
  Fixed a cache bug it exposed: prev_closes cached only the first symbol set
  of the day; now merges per symbol.

## Account route (from the research)

- Prop firm funded accounts that allow bots are almost all futures or FX
  (Topstep, Tradeify, MyFundedFutures). Several ban autonomous bots or running
  from a server, and most people fail the evaluation. Not a realistic fit for a
  US stock bot.
- Realistic path: own Alpaca margin account once paper results look good.
  Under $25k the pattern day trader rule allows 3 day trades per 5 business
  days; above $25k, unlimited. Shorting needs margin regardless.
- NQ (Nasdaq 100 futures) is a possible later adaptation if the prop route is
  ever wanted: same tech exposure in one instrument, no PDT rule, big leverage
  (micro contract roughly $40k exposure for $1.5k margin). Parked for now.

## Costs

Alpaca free. Railway a few dollars a month. Claude news check, if turned on,
cents per day with a small model.

## Next steps

1. Done: keys in `.env`, tests pass, dry-run scan works.
2. Push to GitHub (`gh repo create dipbot --private --source=. --push`),
   deploy on Railway, add the two keys as variables.
3. Let it run on paper for a few weeks. Read `trades.log` before touching any
   number.
4. Decide later: wire up the Claude news judgement, tune per-name triggers,
   keep or drop the short side.
