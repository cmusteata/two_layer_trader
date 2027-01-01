# Two-layer trader

An automated trader for a Robinhood agentic account (real money). **Only one setup buys now: the sell-off reversal. The second one, gap-down, is ON HOLD
since 2026-12-22, because its last 6 months were negative.**

Code decides and enforces every trade and every risk limit. No AI model runs in the trader. The whole project (research, code, tests and about 170 versions) was built with Claude Code.

The story behind it, including what broke and what didn't work: [Software engineering isn't about coding anymore. It's about guardrails](https://www.linkedin.com/pulse/software-engineering-isnt-coding-anymore-its-lessons-from-musteata-ojapc/)

**Disclaimer:** a personal project trading a small real-money account. Not investment advice. Past results don't predict future ones. Use at your own risk.

**To run it you need:** a Robinhood agentic trading account and Python 3.

It buys in regular hours only (9:30-16:00 ET), never in premarket, after hours or overnight.

Current version: `trader/__init__.py`. Changes per version: `CHANGELOG.md`. Current state and open items: `HANDOFF.md`.
Every live rule with its status: `RULES.md`, its research: `quant/RULES.md`. If this page and RULES.md differ, RULES.md counts.

**Branches:** `main` is the released version, the one the live trader runs. `dev` is work in progress: don't run it
with real money. Pull requests go to `dev`, see `CONTRIBUTING.md`.

## How it works

- **Broker:** Robinhood through its MCP server. Limit orders only. The login is saved and lasts about 7 days;
  `python -m trader` shows when it expires.
- **Data:** Robinhood for live prices, positions and orders; Yahoo (yfinance) for daily history (stock lists and betas).
  The S&P 1500 member list is refreshed once a day after 16:30 ET from Wikipedia.
- **Rule changes:** a live rule changes only when the new rule beats the current one on the same
  historical days with a paired t >= 2 and both halves of the period agree, or when the user decides it. Then it is marked as unproven.

## The setups (`trader/setups.py`)

Each pick gets 1/23 of the account, in whole shares rounded down, at least 1; cash limits the order. While
any sell-off position is open, a pick is never bigger than the first one of that episode.

### Sell-off reversal (`trader/selloff.py`): the only setup that buys

- 8:00 ET: list of liquid stocks (S&P 1500, 20-day average dollar volume >= $20M, last close >= $5) with each
  stock's 60-day beta vs SPY. Only stocks Robinhood trades 24 hours; an unknown one is asked again before its buy.
- Signal: SPY at least 1% below the previous close at 15:50 ET. No buy order from 15:57 on.
- Picks: among the 20 biggest losers of the day in the list, the 5 with the highest beta; spread
  <= 0.6%. A stock already held or skipped is replaced by the next one in the ranking.
- Exit: near the close (from 15:50) 5 trading days later; if SPY is then below its level at the buy, on day 10. All sell-off
  positions are sold near the close of a day SPY is up 3% or more. Stop: 20% under the entry, in regular hours.
- Holds overnight and over weekends.

### Gap-down day (`trader/gapdown.py`): ON HOLD since 2026-12-22, buys nothing

Its last 6 months were negative. It may come back only when a rolling 6 months are positive again. Until then the code buys nothing for it, whatever
the settings say. Its rules, for when it is switched on again:

- Signal: SPY opens at least 0.5% below the previous close.
- Picks: the 3 most volatile stocks of the S&P 1500 (20-day average range >= 4%, 200 at most) that opened >= 3% down, spread <= 0.6%.
- Entry: once a pick trades 1% under its 9:30 price, or at 9:35, whichever comes first (until 9:38).
- Exit: 15:55 ET the same day, 15:50 before a weekend or holiday; emergency stop 10% under the entry. A pick that is also a sell-off pick at 15:50 becomes a
  sell-off position instead.

### Other rules

- When cash is short for a new pick, the trader buys the whole shares it covers and skips the pick if it covers none. Nothing is sold for a pick.
- **Every share in the account belongs to the trader.** 1 share or more of a stock no setup holds becomes a sell-off position, bought that day, with all its exits and
  its stop (not within 10 minutes after the trader sold the same stock). Shares added to a stock a setup holds join that position: one average cost, and
  the setup's exits and stop apply to all of them. When Robinhood changes the number of shares or the average cost, for example by a split, the
  trader takes it over and recalculates the stop. `python -m trader close` sells every share in the account.
- NYSE holidays are skipped. When the exchange closes at 13:00, the times near the close are 3 hours earlier (the sell-off check at 12:50).

## Risk controls

- **Crash breakers** (they stop buys, not exits): down 7% from the day's start: no buys for the rest of that
  day. Down 15% from its peak: none until `python -m trader resume`. Both must still show 60 seconds later.
- **Orders:** limit orders, whole shares. A buy that isn't filled is cancelled, a sale is cancelled and sent again. The trader never sells more than
  is there. An order without an answer is looked up in Robinhood's order list; until it is clear what became of it, the trader buys nothing. There is never a
  second order in a stock while the first is open: a stop waits until an open buy of that stock has ended.
- **Lost records:** if the trader's record of its positions and the copy are both unreadable, all shares in the account become sell-off positions
  bought that day. It says so, and buys nothing that day.
- Robinhood's rate limits are respected, and a dead connection is opened again.

## Commands

    python -m trader              one screen: version, running or not, positions, results, login expiry
    python -m trader start        log in and trade LIVE in the background
    python -m trader restart      stop and start again (after a new version)
    python -m trader stop         stop the trader; positions stay, without stops until it runs again
    python -m trader pause        no more buys until `resume`; exits and stops go on
    python -m trader resume       end a pause; without a pause: allow buys again after the 15% breaker
    python -m trader close        cancel open buys and sell EVERYTHING in the account now (type CLOSE); the setups carry on
    python -m trader money        open questions about deposits and withdrawals; answer with
                                  `money deposit`, `money withdrawal` or `money neither`;
                                  `money record deposit|withdrawal AMOUNT YYYY-MM-DD` adds an old one to `report` only
    python -m trader watch        live feed of what it's doing (Ctrl+C stops watching only)
    python -m trader why          today: picks, buys, exits by reason, failed orders
    python -m trader status       details of the running trader
    python -m trader log          the last events
    python -m trader report       results of all closed trades: number, win rate, profit
    python -m trader shadowhold   shares you sold yourself (`close` or the app), followed as if kept; `--verbose`: each stock
    python -m trader test --price 25   self-tests (no live services, no money)
    python -m trader run          run in this window, LIVE (`start` uses it); `run --paper` trades with fake money

`status`, `log` and `report` with `--paper` show the paper records.

## First-time setup (Windows PowerShell, in the project's folder)

    python -m venv .venv
    .venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    copy config.example.yaml config.yaml
    python -m trader start        self-tests, Robinhood login, then LIVE trading with real money

Later the trader finds `.venv` by itself if it isn't activated.

`config.yaml` (not committed) holds your settings; missing ones get defaults from
`trader/common.py`. Records and logs are in `data/` and `logs/` (not committed).

## Moving the robin folder

The folder that holds `two_layer_trader` and `trader_work`. Stop the trader and close Claude Code first, move it whole, then:

1. A new `.venv` in `two_layer_trader`, see "First-time setup": the old one has the old path in it.
2. The Windows task "TwoLayerTrader research data": the path of `collect_weekly.cmd`, and the two paths inside that file.
3. In `trader_work/repo`: `python tools/lock.py install`, the git hooks name the lock with its full path.
4. `.claude/settings.local.json` there: the allow rule with the full path.
5. The administrator file of Claude Code (`managed-settings.json`): its rules with `~/robin/` and the path of `lock.py` in its hook.
6. Open Claude Code in `trader_work/repo` and trust the folder again: without that the agents' hooks don't run.

## Research

The research scripts and price data are **not public**. Public are the status of each live rule in RULES.md, the main test results in PROBLEMS.md and quant/RULES.md, and what is
still to be tested in HANDOFF.md under "Open items". In the tests on past years the sell-off setup was positive after costs. These tests use today's index
members, so they look better than they should, and live results can be worse.

## Going back to an earlier version

In your own copy: `git checkout rNN -- trader/` brings back the code of version rNN; then `python -m trader restart`.
