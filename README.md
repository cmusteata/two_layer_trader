# Two-layer trader

## Learning mode (what `go` runs)

One stock per run from your Robinhood lists, where one share fits the buying power, picked by its
market context (yesterday's range/POC/VWAP, overnight and premarket range/POC, today's VWAP vs
yesterday's, 20/50/150/200 SMAs, nearest support, HVN/LVN). Buys ONE share at a good location
(at support, bullish context) or after 60 minutes anyway (exploration). No stop, no adding; the
context is recorded every 30 minutes. It exits when the entry location proves bad (support broken
and context bearish), and takes profit by context while in profit (checked every 5 minutes): at
resistance with a weaker setup than at entry, overextended above VWAP with the setup no longer
bullish, or the context turning bearish. After any exit, no re-entry in that stock for 60 minutes. Each closed trade updates how much each context feature is trusted,
and Claude explains why it moved. After 5+ closed trades with net profit: 2 stocks, then more.

## Everyday use: three commands

    python -m trader go --code   LIVE autopilot, Claude Code on your Claude Pro subscription, 24/5
    python -m trader go          LIVE autopilot, Claude API (paid per call), market hours only
    python -m trader             one-screen status
    python -m trader watch       live feed of what it's doing (Ctrl+C stops watching only)
    python -m trader stop        stop

`go` is always live. It self-tests, checks candidate
stocks live on Robinhood (price, actively trading, spread, affordable, order format) and trades up
to 3 that pass, falling back through a list of very liquid stocks; then runs in the background with
all protections and learning on. Every morning before the open the stock list is re-picked the
same way (stocks with open positions are kept). If the broker refuses one stock, only that stock
is dropped; buying halts for the day only if two different stocks are refused.
Everything below is reference only.

Claude (via the API) sets price levels for each stock. Plain code follows them every 5 seconds
and enforces your limits. Claude never places orders directly.
You pick one stock at a time from the command line; settings are in `config.yaml`.

## First time (Windows PowerShell)

    cd two_layer_trader
    python -m venv .venv
    .venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    setx ANTHROPIC_API_KEY "your-key"        # then open a new PowerShell window

## Every time

    cd two_layer_trader
    .venv\Scripts\Activate.ps1

## Commands

Choose the stock once; every command after that uses it:

    python -m trader symbol GRML        choose GRML (checks the symbol has a price)
    python -m trader symbol             show the active stock
    python -m trader test               safety checks at GRML's current price (no money)
    python -m trader setup              Robinhood login + read-only checks
    python -m trader analyze            one Claude pass, paper data; shows the plan
    python -m trader analyze --live     same, with your Robinhood prices and positions
    python -m trader run                paper trading (fake money, real prices)
    python -m trader run --live         real trading (starts immediately)
    python -m trader start [--live]     same as run, but in the background: the prompt stays free
    python -m trader log [--live]       latest plans and orders (for a background run)
    python -m trader stop               stop the running trader (background or not)
    python -m trader quote --live       live price check: value, field, age, raw reply
    python -m trader status             GRML's plan, today's trades, paper account
    python -m trader pause | resume     stop / allow all orders (from a 2nd window)
    python -m trader                    show help and the active stock

Every command prints the active stock first, e.g. `[GRML]`.
To switch stocks, stop `run` (Ctrl+C), then e.g. `python -m trader symbol AAPL`.
Each stock keeps its own plan, so switching back to GRML finds its last plan.
A run only manages the active stock: if you still hold shares of another one, `run` warns you,
because those shares have no stop-loss until you switch back.
Paper and live keep separate records: `data\paper\` and `data\live\` (plan, daily limits,
order log `journal.jsonl`). `status` shows paper records; `status --live` shows live ones.

## Planner: API or Claude Code (--code)

By default Claude plans through the API (API credits, needs ANTHROPIC_API_KEY).
Add --code to analyze, run or start to plan with Claude Code on your Claude subscription:

    python -m trader analyze --live --code
    python -m trader run --live --code
    python -m trader start --live --code

For --code: install Claude Code, run `claude` once and log in with your Claude account
(the subscription, not the Console), then open a new window. The trader runs the official
`claude -p` command, removes ANTHROPIC_API_KEY from its environment (otherwise Claude Code would
bill API credits), lets it only search/read the web, and works in its own empty folder.
Calls count toward your subscription's usage limits, shared with your own Claude use. If a
limit is reached, the plan isn't updated until it resets: no new buys after 2 hours, stops
keep working. config.yaml needs no change.

## Risk management (automatic)

- Size by risk: each trade risks 0.5% of the account between entry and stop.
- Reward/risk: buys need a take-profit at least 1.5x the risk, otherwise they become hold.
- Breakeven: after the price rises by 1x the risk (+1R), the stop moves up to the entry.
- Partial profit: at +1.5R half the shares are sold; the stop is then at least breakeven.
- Trailing stop: after that, the stop follows 1R below the highest price.
- Drawdown limit: 8% below the account's peak => no new buys until `python -m trader resume`.
- Account limits scale with the account: max order 10%, max position 25%, all positions 50%,
  daily loss 2% (then no new buys that day). The dollar limits in config.yaml are no longer
  used; set e.g. `max_order_pct: null` under `management:` to use the config dollar value instead.
- Spread guard: no buys when the bid-ask spread is wider than 0.5% (live quotes).
- `python -m trader report` shows win rate, average win/loss, expectancy and drawdown.
Defaults need no config change; to adjust, add a `management:` section to config.yaml with any
of: risk_per_trade_pct, min_reward_risk, breakeven_at_r, partial_at_r, partial_fraction,
trail_r, max_drawdown_pct, max_spread_pct, max_order_pct, max_position_pct, max_total_pct,
daily_loss_pct.

## Learning from its own trades (automatic)

- After the close each day (when there are new completed trades), Claude reviews them and writes
  up to 5 lessons. Every later plan sees them. `python -m trader lessons` shows them;
  `python -m trader review` runs the review immediately.
- Risk shrinks automatically: 2 losses in a row => half risk; 3 => quarter risk; last 10 trades
  losing money overall => half risk. It returns to normal as results recover, never above it.
- Cooldown: 3 losses in a row on one stock => no new buys in it for 2 days.
- Lessons only shape Claude's plans. The code still checks every plan and enforces every limit.

## Backtesting and weekly self-tuning (automatic)

Once a week, outside trading hours, the trader downloads ~2 years of hourly prices (Yahoo) for
the active stock plus SPY, QQQ, AAPL, MSFT, AMZN, NVDA, AMD and META, replays a fixed pullback entry
rule through its trade management, and tests 96 combinations of breakeven / partial-profit /
trailing-stop settings. A new combination is adopted only if it was best on the older 70% of the
data AND also beats the current settings on the newest 30% it never saw. Risk per trade and account
limits are never tuned.

    python -m trader backtest     results of the current settings, overall and on newest data
    python -m trader tune         run the self-tuning now

Results are in R (1R = the amount risked). Entries use a fixed rule standing in for Claude, so the
backtest measures trade management, not Claude's stock picking.

## Day trading + fast self-improvement (--auto, evolve)

    python -m trader evolve --code --rounds 10   Claude improves the strategy now (minutes)
    python -m trader start --code --auto         day trade it (paper); add --live for real money

- The strategy (trader/strategy_default.py, evolved copies in data/<mode>/strategies/) reads
  5-minute bars and decides entries, stop and target. Default: buy a VWAP pullback that bounces on
  above-average volume in an up day.
- evolve: each round Claude sees the strategy, its backtest on ~60 days of 5-minute bars across
  9 stocks (including 0.05R cost per trade), and all earlier attempts, and writes a new version.
  It is adopted only if it beats the current one on the newest 30% of the data, with enough
  trades and no much deeper drawdown. Unsafe code is rejected; strategy code runs isolated (no
  files, network or system access) and can't change sizing, limits, or order handling.
- With --auto, evolution also runs by itself each day after the close.
- Auto mode: buys on fresh strategy signals, Claude's hourly news check can veto (exit stance),
  all risk management applies, and every position is sold by 3:55 pm ET.

## Entry and stop placement (stop-hunt aware)

Most traders put stops just below obvious levels: recent swing lows, the day's low, the prior
day's low, round numbers. Price often dips through them, triggers those stops, then reverses.
- Entries (auto mode, default `reclaim`): after a strategy signal, wait up to 30 minutes for a dip
  below the nearest obvious level that closes back above it (the stop run failed), then buy.
  The stop goes below that dip's low plus a buffer, clear of other levels and round numbers.
  No failed stop run = no trade: missing a trade is preferred to being stopped out.
- Claude's plans: any stop just under an obvious level or round number is moved further down
  (never up); if that makes reward/risk too low, the buy becomes hold.
- Other methods: `limit` (resting buy inside the zone) and `market` (buy at once). The weekly
  self-tuning compares all three on real 5-minute data and switches only on clear evidence.
- Wider stops don't mean bigger losses: size is set by risk, so the position is smaller.

## Live from day one: small wins, very low losses

Defaults: 0.25% risk per trade, 1% daily loss limit, 4% drawdown limit; breakeven at +0.5R, half
sold at +0.75R, trail 0.75R, take-profit capped at 1.5R, time stop after 30 min without progress.
Auto mode skips new longs when SPY is below its VWAP and its open, and halves risk in unusually
high volatility. The first 3 live trades are 1 share each until real fills are confirmed, and any
rejected live order stops new buys for the day. Use --code so Claude runs on your subscription;
`python -m trader report --live` shows profit after any API cost.

## 24/5 with --code, regular hours with the API

- `--code` (Claude on your subscription, no per-call cost): trades premarket, regular, after-hours
  and overnight (Sun 8 pm - Fri 8 pm ET), with Claude's hourly check around the clock. Learning is
  continuous: strategy evolution twice a day (max 10 rounds per day of new data), a review after
  every new completed trade, daily tuning, also on weekends; all within the usage budget. Day trades may be held overnight on weekdays but are closed by
  Friday 7:55 pm. If the stock isn't accepted in a session (e.g. not in Robinhood's 24 Hour
  Market), only that session is dropped.
- Without `--code` (API, paid per call): regular hours only; learning runs outside trading hours
  (daily evolution and review, weekly tuning).
- `--sessions ...` still overrides either default.

## Claude usage budget (automatic)

Every Claude call's cost is measured (API dollars, or the cost-equivalent Claude Code reports
for subscription use) and kept within a daily budget: $8/day subscription-equivalent with --code
(sized so a Pro plan keeps most of its limits for your own use), $2/day real money with the API.
At 60% of the budget strategy evolution pauses, at 85% reviews pause and live checks slow to
every 2 hours, at 100% live checks pause. Stops, exits and limits never depend on Claude.
If Claude Code reports a usage limit, Claude pauses 1 h, then 2 h, then 4 h instead of retrying.
Evolution: at most 10 rounds per day of new data, and each extra round on the same data must
clear a higher bar. To change budgets, add under `management:` in config.yaml:
claude_code_daily_budget_usd / api_daily_budget_usd. `python -m trader status` shows today's use.

## Profit-funded learning

Realized LIVE profit (never paper, never open positions) funds extra Claude API tokens:
50% of it (token_reinvest_pct) minus all API spent so far, spread over ~3 days. With --code,
when the subscription budget or limit runs out, calls switch to the API paid from that pool
(needs ANTHROPIC_API_KEY set). With the API, the daily budget becomes $2 + the pool's daily share.
As the pool grows, evolution learns on up to 20 stocks instead of 8 and live checks run more often.
No profit => no extra spending. `status` shows profit, tokens spent, and what's available.

## Goal: profits cover expenses

`python -m trader report --live` lists expenses since the first run: Claude API tokens plus the
Claude Pro subscription spread per day (subscription_monthly_usd, default $17 = Pro billed yearly),
the break-even profit per day, live realized profit, and whether the goal is met. With --code, API
tokens are only bought from profits; a "credit balance too low" reply pauses Claude (backoff).

## Safer, faster improvement

- Champion/challenger: an evolved strategy that wins its backtest becomes a CHALLENGER. It trades
  live only after it also beats the live strategy on 20+ trades from days AFTER it was chosen
  (checked daily); otherwise it's discarded. `status` shows the current challenger.
- Locked holdout: the newest 15% of data is never used to choose; a candidate must not lose there.
- Robustness: every number in the strategy's PARAMS is nudged -15% and +15%; a version whose
  results collapse is rejected as fragile (lucky).
- Daily stock pick (auto mode): between 8 and 9 am ET, liquid stocks are ranked by how the live
  strategy has done on each (after costs, newer data weighted); the best becomes the active stock
  if no position is open. `python -m trader scan` shows the ranking; `--apply` switches now.
- Earnings/news blackout: Claude flags earnings or major scheduled news within ~1 trading day;
  buys are blocked for that stock.
- Real costs: live entry slippage is measured on every fill; after 5 fills, backtests and
  evolution use the measured cost instead of the 0.05R default.

## Activity controller (more trades, more learning)

Level 0 strict: entry only after a failed stop run within 30 min; 3 stocks.
Level 1 normal (start): failed stop run within 60 min, smaller dips count; 5 stocks.
Level 2 active: enter on the strategy signal at once; the stop is still placed beyond the obvious
levels (never just under one); 5 stocks.
After a regular session with no buys: one level up. When recent trades lose money: one level down
(and never up while losing). Risk per trade and all limits are the same at every level.

## Stock universe: your Robinhood lists

When connected to Robinhood (go / live), the universe is your Robinhood lists (all of them, or only
those named under `management: robinhood_lists: ["..."]`), stocks/ETFs only. In 24/5 mode (--code)
only stocks Robinhood reports as eligible for the overnight session are kept (get_equity_tradability).
Generic filters only (tradable, affordable, liquid enough); then the strategy's record and live
checks decide. Yahoo is used only for 5-minute price history. `go` also warns if Robinhood requires
your manual approval for agent orders (then they would never execute on their own).
Without Robinhood lists, the Yahoo-screen universe below is used.

## Dynamic stock universe (no fixed list)

Each morning (and at `go`), the universe is rebuilt from the live market: Yahoo's most-active,
gainers, losers, small-cap and growth screens (hundreds of symbols), then one batch of daily bars
filters to stocks that are affordable (one share within the max order), >= $2, >= $20M traded per
day and moving 1.5-8% a day; the top 40 by liquidity x movement are backtested on 5-minute bars
with the live strategy, and the best that pass the live Robinhood checks are traded. Evolution and
tuning draw their extra data from the top of the same universe. If the screens are unavailable,
the last universe built is used. Yahoo's raw warnings are silenced. Requires yfinance >= 0.2.54
(`pip install -U yfinance`).

## Shadow learning and wider watching

- Autopilot watches 12 stocks at the normal level (15 at active, 5 at strict), fetched in one batch
  download per minute. A red market (SPY below VWAP and open) halves the risk per trade instead of
  blocking buys, except at the strict level.
- After each regular session, the live strategy is replayed on TODAY's bars for the whole universe
  (up to 40 stocks): every trade it would have taken and how it would have ended is recorded in
  data/<mode>/shadow.jsonl. Reviews use these shadow trades too, and losing shadow results make
  the activity level more selective. `status` shows a shadow summary.
- In autopilot, `status` shows Claude's hourly check as a veto (no veto / exit / earnings), since
  "hold" never blocks strategy buys.

## Per-stock limits

Account-wide (they protect your money): total exposure, daily loss, drawdown, risk per trade.
Per stock: position size (risk / that stock's stop distance); stop band = about 0.3x-2x the stock's
own typical daily range (0.5%-25%); position also <= 5% of the stock's average 5-minute dollar
volume; at most 3 trades per stock per day; account trades/day = max(config, 2 x stocks watched),
up to 30.

## Notes

- Expensive stocks: if one share costs more than `max_order_usd`, it's never bought.
  `test`, `analyze` and `run` warn you; raise `max_order_usd` and `max_position_usd` to trade it.
- Sessions: `sessions: [regular]` = 9:30-16:00 ET. Claude runs every `every_minutes`
  (60 => 7 runs a day).

## What the code always enforces

Order, position and total size caps; a daily loss limit (no new buys after it); a trade cap;
stops 2-15% below price and below the entry; limit orders only (never market orders); no new
buys if a stock's plan is over 2 hours old, while stops keep working; `pause` blocks everything.
