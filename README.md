# Two-layer trader

**Two layers:** code decides and enforces every trade and every risk limit; Claude explains trades and reviews results, but never places orders. The whole project (research, code, tests and 150 versions) was built with Claude Code.

The story behind it, including what broke and what didn't work: [Software engineering isn't about coding anymore. It's about guardrails](https://www.linkedin.com/pulse/software-engineering-isnt-coding-anymore-its-lessons-from-musteata-ojapc/)

**Disclaimer:** a personal project trading a small real-money account. Not investment advice. Past results don't predict future ones. Use at your own risk.

**To run it you need:** a Robinhood agentic trading account, Python 3, and Claude Code (optional: a Claude API key as backup).

An automated trader for a Robinhood agentic account (real money). It buys only on two market setups
that were tested on years of history and found profitable after costs. It trades regular hours only
(9:30-16:00 ET); nothing is bought in premarket, after hours or overnight.

Current version: see `trader/__init__.py`. Changes per build: `CHANGELOG.md`. Current state,
commands and open items: `HANDOFF.md`. Every live rule with its evidence: `RULES.md`.

**Branches:** `main` is the released version, the one the live trader runs. `dev` is work in progress: don't run it
with real money. Pull requests go to `dev`, see `CONTRIBUTING.md`.

## How it works

- **Broker:** Robinhood through its MCP server (`https://agent.robinhood.com/mcp/trading`), read and
  order tools on the agentic account. Limit orders only. Login is saved and lasts about 7 days;
  `python -m trader` warns before it expires.
- **Data:** Robinhood quotes and bars for decisions; Yahoo (yfinance) for daily history (betas,
  volatility lists, research). The S&P 1500 member list is refreshed daily after 16:30 from Wikipedia.
- **Claude:** does not choose trades. Claude Code (Claude subscription) writes a plain-words
  explanation for closed trades and a daily review; the Claude API is the backup when Claude Code
  is unavailable (capped per day). Entries, exits and limits are plain code.
- **Rule changes:** a live rule changes only when the new rule beats the current one on the same
  historical days with a paired t >= 2 and both halves of the period agree. Weaker results are
  logged as "unproven" and re-tested later. User rules can be exceptions.

## The two setups (`trader/setups.py`)

Each pick is sized at 1/23 of the account (whole shares rounded down, at least 1; cash limits the order). While
any sell-off position is open, the pick size is capped at its value when that episode began.

### 1. Market gap-down day (`trader/gapdown.py`)

- 8:00 ET: list of the 200 most volatile S&P 1500 stocks (20-day average range >= 4%).
- Signal: SPY opens at least 0.5% below the previous close.
- Picks: the 3 most volatile listed stocks that opened >= 3% down, spread <= 0.6%.
- Entry: each pick is bought once it trades 1% under its 9:30 price, or at 9:35, whichever comes
  first (retries to 9:38).
- Exit: sold at 15:55 the same day; emergency stop -10%; no other stop.
- No signal: no gap-down buys that day.

### 2. Sell-off reversal (`trader/selloff.py`)

- 8:00 ET: liquid list (S&P 1500, 20-day average dollar volume >= $20M, price >= $5) and each
  stock's 60-day beta vs SPY. **Only stocks Robinhood trades 24 hours are kept** (user rule, r150);
  a stock whose status is unknown is checked again before its buy and skipped if not eligible.
- Signal: SPY at least 1% below the previous close at 15:50.
- Picks: among the 20 biggest losers of the day in the list, the 5 with the highest beta; spread
  <= 0.6%. A stock already held (or skipped) is replaced by the next one in the ranking.
- Exit: at the close 5 trading days later; if SPY is then below its level at the entry, held to
  day 10. All sell-off positions are sold at the close of any day SPY is up >= 3% (rally exit).
  Stop -20% under the entry.
- Holds overnight and over weekends.

### Rules shared by both setups

- A gap-down pick that is also a sell-off pick at 15:50 becomes a sell-off position instead of
  being sold at 15:55 (handover).
- When cash is short for a new pick, sell-off positions on day 4 and in profit are sold first
  (largest profit first); losers, younger positions and gap-down positions are never sold for this.
- Stocks bought by hand are adopted as `manual` positions: kept until you sell them, stop -20%
  under their average cost, not counted in the pick size. Shares added or sold by hand in the
  Robinhood app are followed (average cost, partial sales recorded at the real price).
- Exchange calendar: NYSE holidays are skipped; on 13:00 early closes the close-relative times move
  3 hours earlier (sell-off check 12:50, gap-down sale 12:55).

## Risk controls

- **Crash breakers** (setup buys only): account down 7% from the day's start -> no setup buys that
  day; down 15% from its peak -> none until `python -m trader resume`. A breach must still show on
  a reading 60 seconds later.
- Cash is the main limit on setup buys (position and total ceilings are set to buying power, so a
  higher-ranked pick is never skipped for its size). A single share above the max position is
  skipped for the next pick.
- Orders: limit only, whole shares; unfilled orders are cancelled and resent or dropped; never
  sells shares it doesn't hold; a position must be missing on 3 fresh reads before it counts as gone.
- Robinhood rate limits are honoured (buys wait out a throttle instead of moving down the list);
  a dead MCP session is reconnected.
- `python -m trader close` sells everything now (type CLOSE to confirm); the setups carry on.

## Everyday use

    python -m trader              one-screen status: version, positions, per-setup results, login expiry
    python -m trader start        start the live trader in the background (refuses if one is running)
    python -m trader restart      stop and start again (after a new build)
    python -m trader stop         stop
    python -m trader watch        live feed of what it's doing (Ctrl+C stops watching only)
    python -m trader why          today: picks, buys by kind, exits by reason, failed orders
    python -m trader close        sell all positions now (asks you to type CLOSE)
    python -m trader resume       allow setup buys again after the -15% breaker

Reference commands:

    python -m trader shadowhold   positions sold early (by you or by rule) followed as if kept
                                  (--verbose: per stock with beta)
    python -m trader rallies      every SPY +3% day since 2008: driver, macro or not, SPY after 1/5/10 days
                                  (rallies note YYYY-MM-DD driver="..." macro=yes|no why="...")
    python -m trader macro        market reading for the current session (--all: full detail)
    python -m trader mag7         the 7 largest stocks: prices, votes, shocks
    python -m trader report       results, win rate, fill cost per setup
    python -m trader lessons      Claude's lessons from closed trades
    python -m trader show [date]  what was learned this cycle
    python -m trader stats        support/resistance level statistics
    python -m trader test --price 25   self-tests (no live services, no money)

The macro, MAG7 and overnight readings are recorded for research; they do not decide trades.

## First-time setup (Windows PowerShell)

    cd two_layer_trader
    python -m venv .venv
    .venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    copy config.example.yaml config.yaml
    python -m trader setup        Robinhood login + read-only checks

Optional: `setx ANTHROPIC_API_KEY "your-key"` (API backup for Claude), and Claude Code installed
and logged in with your Claude account (`claude` once). The trader re-runs itself with `.venv`
if it isn't activated.

`config.yaml` (not committed) holds your settings; missing settings get defaults from
`trader/common.py`. Records, logs and research data live in `data/` and `logs/` (not committed).

## Research

The research scripts and cached price data live in `data/research/` on the author's computer and
are **not public** (not in this repository). What is published: the status and the main
test results of each live rule in RULES.md, and what is still to be tested in HANDOFF.md under "Open items".
The full log of tested and rejected ideas is private. Backtests use today's index members, so they are
flattered by survivorship; live fills are compared with the backtest per setup.

## Older code still in the repository

The learning-mode momentum trader (`learnmode.py`, `playbook.py`), the Claude-planned strategy mode
(`executor.py`, `risk.py`, `evolve.py`, `strategy*.py`, `scanner.py`, `shadow.py`, `activity.py`) and
their commands (`run`, `analyze`, `evolve`, `tune`, `backtest`, `scan`, `symbol`) are kept for
rollback but **do not trade**: since r99 live money goes only to the two setups above. Their exit
rules still manage any older position they opened.

## Rollback

`git checkout rNN -- trader/` restores an earlier build's code; then `python -m trader restart`.
