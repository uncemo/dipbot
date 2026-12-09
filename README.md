# dipbot

A small, autonomous paper-trading bot. It watches a hand-picked list of US tech
stocks and fades moves that look like overreactions, scaling in as they deepen:

> If a name on the list drops one step on the day and there is no clear bad
> news behind it, buy a first slice. Add a bigger slice at two steps, three,
> four. Take profit when the price claws back part of the average discount.
> Give up one step past the last slice. Spikes are shorted the same way.
> Always be flat before the day ends.

No algorithms, no indicators. The judgement is in the watchlist; the bot just
does the mechanical part without panicking.

## Status

Paper money only, and deliberately so: `paper=True` is hardcoded. It has run
unattended on Railway against an Alpaca paper account since October 2026, with
every decision journaled in Postgres. The first weeks were a wash (58 round
trips, 60% winners, net slightly negative), which is exactly what the journal is
for: the exit-reason breakdown in `report.py all` shows where the money goes.
Treat it as a working platform for testing the idea, not a proven strategy.

## Layout

| file | what it is |
|---|---|
| `watchlist.py` | the tickers you trust, each with its own step size and long/short bias. Edit freely. |
| `db.py`, `report.py` | trade journal in Postgres (Railway add-on): every entry, exit and skip with its reason and the dials at the time; `report.py` prints a day or the whole record. |
| `config.py` | every number: budget per name, slice fractions, take profit, stop, timings, shorts on/off, news keywords |
| `strategy.py` | the rule itself, as a few tiny pure functions |
| `news.py` | news filter: keywords first (bad news blocks longs, good news blocks shorts), then Claude reads the headlines if the keywords found nothing |
| `bias_meter.py`, `news_lean.py` | Claude reads the market three times a day and sets BIAS; and reads each name's own headlines and tilts that name's long/short budget |
| `earnings.py` | earnings blackout: a name is left alone on its report day and the day after (dates from Yahoo, refreshed daily) |
| `broker.py` | Alpaca wrapper. Reads positions back from Alpaca so restarts are safe |
| `main.py` | the loop |
| `test_strategy.py` | sanity tests |

## The rule in numbers

Moves are measured **in excess of the index** (`MARKET_SYMBOL`, QQQ by
default). A stock down 3% on a day QQQ is down 3% has moved 0 steps: that is
the market, not an overreaction. The ladder and the stop count excess steps;
the stop also fires on the raw move so a market-wide crash still gets cut.
Take profit is on the position's own P&L and stays absolute.

Two dials at the top of `config.py` do the day-to-day steering. `RISK`, 1 to
6, sets the per-name budget (5/10/20/30/40/50% of equity), the cap on open
names (4/6/6/8/10/20) and the daily stop (0.5/0.95/1.5/1.95/3/5%, which
closes everything when hit). `BIAS`, -1 to +1, tilts the book: +1 longs only, -1 shorts only, +0.5
shorts at half size. With `BIAS_METER` on (default) the bot sets BIAS itself:
at 7:45, 11:30 and 14:30 ET it reads SPY/QQQ trend, watchlist breadth and the
market-wide headlines, asks Claude for a lean, caps it at +/-0.75 and uses
that until the next reading; the manual BIAS is the fallback. Every reading
is logged ("BIAS METER -0.25 (lean short): ...") and journaled. On the same
schedule, with `NEWS_LEAN` on (default), Claude also reads each watchlist name's
own headlines and gives it a lean between -1 and +1, capped at +/-0.5: good news
makes that name's dip buys bigger (x1.5 at most) and its spike shorts smaller
(x0.5), bad news the reverse, no news means 0. The ladder still only fires on a
price move; the lean changes size and side, never the trigger. Leans are logged
("NEWS LEAN NVDA +0.50: ...") and journaled, and the entry line shows the one in
force. Everything below those in the file is advanced.

Money: each name may use at most `PER_NAME_PCT_OF_EQUITY` of the account,
set by `RISK` (10%, so $10,000 per name on a $100k account at RISK 2). Buying
power is checked before every slice, so a RISK level beyond the account's margin
(2x on a plain paper account, 4x with day-trading buying power) simply stops
adding names when the margin runs out. That budget is split into
seven slices `TRANCHE_FRACTIONS = [0.20, 0.16, 0.15, 0.14, 0.13, 0.12, 0.10]`.
The first is bought one step down, then one more every half step. Slices are
front-loaded: most moves revert after one to three levels, so that is where
the money works; by the last slice the stop is close and the move may be real.

Example, Apple with a 1.5% step, $40,000 budget, QQQ flat:

| day move | action | money in |
|---|---|---|
| -1.5% | buy slice 1 | $8,000 |
| -2.25% | buy slice 2 | $14,400 |
| -3.0% | buy slice 3 | $20,400 |
| -3.75% | buy slice 4 | $26,000 |
| -4.5% | buy slice 5 | $31,200 |
| -5.25% | buy slice 6 | $36,000 |
| -6.0% | buy slice 7, fully in | $40,000 |
| -7.5% | stop loss, one step past the ladder | out |

Take profit: when the price recovers `TAKE_PROFIT_FRACTION` (30%) of the gap
between the average entry and yesterday's close, with a 0.6% floor. If the
average entry sits 4% below the close, the target is +1.2% on the whole
position. Shorts are the mirror image on the way up.

Risk limits (`config.py`, each `None` to switch off): `MAX_DAILY_LOSS_PCT`
(set by `RISK`) stops new entries once the day is down that much, open P&L
included, and with `DAILY_LOSS_FLATTEN` closes everything open at that moment;
`MAX_POSITION_LOSS_PCT` (3%) closes any position down that much on its own
P&L, regardless of the ladder; `MAX_GROSS_EXPOSURE_PCT` and
`MAX_NET_EXPOSURE_PCT` cap total and long-minus-short exposure as a share of
equity; `STALE_POSITION_MINUTES` closes a position still at one slice after
that long. The daily and per-position limits are on by default.

Biases: each name in `watchlist.py` can tilt its budget per side, by hand:
`n(2.0, short=0.5)` shorts META at half size, `n(3.0, short=0)` never
shorts it, `n(2.0, long=1.5)` buys its dips 50% bigger. On top of that the
S&P sets the tape for the day (`MARKET_BIAS_*` in config): when SPY is more
than 0.75% up, shorts fight the tape and get half the budget; more than
0.75% down, longs do. Set `MARKET_BIAS_AGAINST = 0` to skip against-the-tape
trades entirely, or `MARKET_BIAS_MANUAL = "long"` to call the tape yourself.

Everything is recomputed from Alpaca's own numbers each scan (position average
entry, yesterday's close, today's order history), so restarts lose nothing.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # paste your Alpaca PAPER keys in
python test_strategy.py                              # should print "all good"
python main.py --once --dry-run                      # one scan, no orders
python main.py --dry-run                             # loop, no orders
python main.py                                       # loop, paper orders
```

Get the keys at app.alpaca.markets: flip the toggle to **Paper**, then
"API Keys" on the right. The code hardcodes `paper=True`, so live keys would be
rejected anyway. `ANTHROPIC_API_KEY` (an `sk-ant-api03-...` key from
console.anthropic.com) is optional: without it the news filter runs on keywords
only, the bias meter keeps the manual `BIAS` and the news leans stay 0. The bot
tests the key at startup and logs an ERROR if it is rejected.

Everything the bot does goes to the console (and to `trades.log` locally).

## How a day looks

- Market closed: sleeps, wakes every 30 min to check.
- 8:00 ET: pre-market trading starts (`EXTENDED_HOURS`). Alpaca takes orders
  from 4:00, but the free IEX feed only has prices from about 8:00, so the day
  is 8:00 to 17:00 ET by default; on the paid SIP feed set 5.5 h / 4 h for the
  full 4:00 to 20:00. Outside 9:30 to 16:00 every order is a limit priced 0.3%
  through the quote (Alpaca rejects market orders then); a name with no trade
  or sane two-sided quote in the last 2 minutes is skipped, and an unfilled
  limit is cancelled after 60 s.
- First 5 minutes after 8:00, 9:30 and 16:00 ET: waits, prices are noise.
- Every 15 s after that (2 s right after a slice goes in, so a ladder fills in seconds): checks open positions for take profit / stop, then
  checks each name's day move against its ladder and adds a slice if the price
  has crossed a level it has not bought yet (one slice per scan).
- Before the first slice: skips the name if it is in its earnings blackout
  (report day and the day after), then pulls the last 12 h of headlines from
  Alpaca's news feed; if a keyword in a headline that names the company
  explains the move, that name is left alone for the day. Headlines that only
  carry the ticker tag (a rival's news) go to Claude instead.
- 4:50 pm ET (10 min before the day ends): closes everything, retrying until flat, then sleeps.

Once a name has been exited (profit or stop) it is not re-entered that day
(configurable). Max open names is capped.

## The journal

With `DATABASE_URL` set (Railway's Postgres plugs it in) the bot writes every
decision to Postgres: entries and exits with price, day move, QQQ move, RISK
and BIAS; skips with the headline or Claude verdict; a halt when the daily
stop fires. At the end of each day it rebuilds the day's round trips from
Alpaca's real fills into `trades` and writes the day's equity line to `days`.

    railway ssh --service dipbot -- python report.py            today
    railway ssh --service dipbot -- python report.py all        everything, with totals by exit reason
    railway ssh --service dipbot -- python report.py sync 2026-10-13   rebuild a day from Alpaca

## Push to GitHub

```bash
git init
git add .
git commit -m "dipbot foundation"
gh repo create dipbot --source=. --push              # or create it on github.com and git remote add origin ...
```

`.env` and `trades.log` are gitignored. Never commit keys.

## Deploy on Railway

1. Railway dashboard, **New Project**, **Deploy from GitHub repo**, pick `dipbot`.
   It detects the Dockerfile automatically.
2. In the service, **Variables**, add `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`
   and `ANTHROPIC_API_KEY`.
3. **Settings**: this is a worker, not a web app, so there is no port to expose.
   If Railway offers to generate a domain, skip it.
4. Deploy. Watch **Logs**; you should see "Started. 18 names, 7 ladder levels, ...".

Every push to `main` redeploys. The process restarts on deploy but reads
positions and today's fills back from Alpaca on startup, so nothing is lost.
Railway's filesystem is wiped on each deploy, so `trades.log` does not
survive there: the Postgres journal and `report.py` are the record.

Cost: a worker that mostly sleeps lands around $1 to $3 a month.

## Tuning

Sensible first experiments:

- Step sizes in `watchlist.py`: if a name hits slice 1 every day, raise it; if
  it never fires, lower it or accept that it is a calm stock.
- `TRANCHE_FRACTIONS` and `LADDER_LEVEL_STEPS`: more, smaller slices means
  smoother averaging; fewer, bigger ones means more money in early. The
  ladder depth is start + (slices - 1) x level step, keep it in mind when you
  change either.
- `TAKE_PROFIT_FRACTION` vs `STOP_STEPS_BEYOND_LADDER`: the stop is wide by
  design (a full ladder plus a step), so the wins need to be frequent. Watch
  the win rate in `report.py all` before touching either.
- `SHORTS_ENABLED`: turn off if the short side keeps losing; spikes on no news
  in AI names can keep going longer than dips do.
- Keyword lists: add whatever you see slipping through in the logs.
- `MARKET_SYMBOL = None` to go back to raw day moves (not recommended).
- `EARNINGS_MANUAL` in `config.py` if Yahoo has a date wrong; the log prints
  the next report dates at startup so you can check them.

Claude is used in three places, all optional and all needing
`ANTHROPIC_API_KEY`: the news veto (`USE_CLAUDE_FOR_NEWS`, once per name per
day when the keywords find nothing, logged as `Claude on SYM: YES: ... / NO`),
the bias meter (`BIAS_METER`, three calls a day) and the news lean
(`NEWS_LEAN`, three calls a day for the whole list). Together that is well
under a dollar a day. Every verdict is logged and journaled, so judge each one
from the record and switch it off if it costs more than it saves.

## Going live later

The code only needs `paper=False` in `broker.py` and live keys. Before that:
track at least a couple of months of paper results in the journal, and know
the account rules: shorting needs a margin account, and under $25k in a US
margin account you get 3 day trades per 5 business days (pattern day trader
rule). Prop firm funded accounts mostly cover futures and forex, not US stocks,
and most ban or restrict bots, so your own account is the realistic path.
