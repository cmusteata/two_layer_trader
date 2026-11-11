# Two-Layer Trader: Handoff (version 2026.11.10-r71)

Kept up to date in the repository after every build (see CLAUDE.md). To start a new conversation: share the repository (or attach its code) and this file.

## Working agreement
See CLAUDE.md (short replies, no unasked fixes, batched builds, tests before every commit, never restart the trader).
Updating: Claude Code edits the repository in place; the user restarts the trader:
`python -m trader stop` then `python -m trader go`.

## Environment
- Windows, PowerShell, project at `C:\Users\muste\robin\two_layer_trader`, Python venv `.venv` (trader re-runs itself with `.venv` if not activated).
- Broker: Robinhood agentic account ****0001 via MCP (`https://agent.robinhood.com/mcp/trading`), ~$2,000; buying power ~$1,890.
- Claude: Pro plan (prepaid yearly) via Claude Code (`--code`); API key set (`ANTHROPIC_API_KEY`), balance auto-reloads under $5.
- `config.yaml` (user's):
  ```yaml
  management:
    robinhood_lists: ["Swing"]   # user's Robinhood list (was "Crash" earlier)
  analyst: {model: claude-sonnet-5-5, every_minutes: 60, notes: "..."}
  limits: {max_trades_per_day: 10, stop_distance_pct: [0.02, 0.15]}
  paper_cash: 5000
  ```
  Missing settings get defaults in `common.load_config`.

## Everyday commands
`go` (start/restart; always live, Claude Code first, API backup; no options), `python -m trader` (status), `watch` (live feed),
`why` (today: picks, buys by kind, exits by reason, failed orders), `show [YYYY-MM-DD]` (what was learned this cycle vs the previous one: results, weight changes, signal results, new lessons, plan check), `stop`, `report`, `lessons`, `bars --live` (read-only Robinhood bars check).

## Standing instruction (2026-11-10)
Improve the trader on my own: analyse, decide, build, ship without asking. Trade every day and every session; never add rules that switch trading off; manage risk by size, positions, stops, order type, context exits.

## The playbook (r68, `trader/playbook.py`, default `exit_mode: policy`)
- **Day type** every 5 min: breadth (share of watched stocks above yesterday's close; premarket = gapping up) + SPY day %: up (>=55%, SPY>=0) / down (<=40% or SPY<=-0.3%) / neutral; 2 readings to change (`state["daytype"]`, event `day_type`).
- **Macro (r69, `macro.py`):** SPY/QQQ/IWM, RSP-SPY, HYG, XLY-XLP, IEF/SHY/TLT (10Y/2Y proxies; IEF <= -0.3% = yield spike), VIX (index), BTC (crypto), USO (recorded) -> score [-1,+1]; day type: macro <= -0.5 -> down, >= +0.5 with breadth >= 45% -> up; premarket without breadth -> macro decides. `state["macro"]`, event `macro`.
- **Modes:** full = regular hours on up/neutral days (max 15 positions); defensive = down days and all extended hours (max 3, tightest spreads, momentum alone is enough to enter, entries at the bid then the midpoint, cancelled after 1/3 min in total, fast exits). Giving back half the day's best -> max 3 (never 0).
- **Opening (up/neutral):** 9:20-9:29 premarket starters (3 strongest gappers >=1%, active, spread<=0.5%); 9:30-9:35 record ranges from quotes; 9:35-11:00 breakout above range high -> buy at the ask, stop range low (max -3%), hold to 15:55 (`state["orb"]`).
- **Exit policies:** patient (judge 15 min: cut<=-0.5% / trail 1%; -1% emergency; 120 min), fast (1 min, -0.2%, trail 0.5%), fast_ext (3 min, cut at a loss, trail 0.1%), hold_close (structural stop, sell 15:55). Defaults: momentum->patient, defensive->fast/fast_ext, opening->hold_close. Day turns down: patient->fast, hold_close->patient.
- **Self-tuning:** per context (kind|hours|day type) the live policy is the shadow-best if it beats the default by 0.05%/trade with 50+ results each (`PB.choose`, event `policy_choice`, `state["policies"]`).
- **Fridays:** buys until 3:30 pm and in after hours; flat 3:50-4 pm and 7:45-8 pm.
- Evidence (11-06/09/10 replays): breakouts on gap-ups +2.4%/trade (41, both up days positive, none on the down day); premarket at 9:25 +1.6%; holding to 15:55 beat 11:00/12:30 exits and tight trails; extended hours and down days negative under every exit (traded defensively to keep learning).

## Older learning-mode rules (`trader/learnmode.py`; still used for momentum picks and by exit_mode classic/regime)
- **Universe:** the user's Robinhood list(s) (`get_watchlists`, `get_watchlist_items`), stocks/ETFs only; generic filters (price >= $2, one share fits, >= $20M/day, daily range 1.5-8%; no top-N cut for user lists). Re-read every 30 min (`universe.refresh`); new day rebuilds. Stocks not eligible overnight (`get_equity_tradability`) stay in the universe but are skipped 8 pm-7 am.
- **Bars:** Robinhood `get_equity_historicals` (interval `5minute`, `bounds` = `24_5`, fallback `extended`, then Yahoo). Answers must stay under 1 MB (~5,000 bars): requests are sized (`MAX_BARS_PER_CALL` 2400; scan uses a 30-hour lookback, ~6 stocks per call; 7-day context 1 stock per call) and halved if rejected. Yahoo has NO premarket/overnight volume, so a Yahoo fallback makes every stock "too thin" outside 9:30-4 (logged as `bars_fallback`/`bars_error`). Before r60 the scan always fell back to Yahoo: no premarket entries and none before 10:00. Session keys: `YYYY-MM-DD`, `... pre`, `... post`, `... night` (8 pm-4 am).
- **Leaders only (r66):** a pick needs momentum on, volume rising, day gain >= 1% and >= 1 point over SPY (quote previous close); ranked by strength vs SPY, learned score breaks ties; re-checked at the buy. Pacing: max 2 buys per 15 min. Weak market (< 25% of active stocks up on the day): max 3 positions.
- **Pick:** scans the whole universe (one batch of bars, cached 5 min), drops stocks below the liquidity minimum, ranks by momentum, fully scores the top 20 with learned weights; one share (or current size) must fit buying power. Up to 5 picks are watched at once (`learn_max_picks`, `state["picks"]`); one buy per loop, nothing new until it fills.
- **Liquidity minimum** (last hour of current-session 5-min bars): $2k/5 min in every session (sanity floor; orders are $5-$400); trades in >= 9 of 12 bars; at least 2 bars into the regular session (6 in others). Checked at pick and at buy.
- **Spread rule:** buy only if the quoted spread <= 0.25% regular / 0.5% extended (`SPREAD_MAX`, config `management.spread_max`) AND <= half the 5-min ATR (`SPREAD_ATR_MAX`, `management.spread_atr_max`), limit = ask; discretionary sells wait while spread > 0.5% / 1% (max 30 min), then sell at the bid; stops and Friday close sell at the bid immediately.
- **Entry (buy weakness):** momentum on (9-EMA > rising 20-EMA, price > rising VWAP) + pullback (>= 0.5 ATR below the 1-hour high, near the 20-EMA, and within 2 ATR of VWAP). If momentum but no pullback after 60 min: exploration buy only if within 2 ATR of VWAP; still extended -> pick dropped, rests 1 h. No momentum after 60 min: re-pick another stock.
- **Exits (r67, default `exit_mode: regime`):** by the market's direction (SPY momentum on, or above VWAP and up on the day = up; else weak). Up: stop -1%, trail 1% under the high once up 1%, max 120 min. Weak: take +0.3%, stop -0.25%, max 15 min. Stops sell at the bid at once; take-profit/time exits follow the spread rule. Shared with shadow trades (`regime_exit`).
- **Classic exits (`exit_mode: classic`, kept for rollback):** momentum gone (2 closes below 20-EMA, momentum off, AND a close below VWAP); in profit with no new high for 60 min (stalled); no follow-through within 90 min; bad entry location (support broken + context bearish); loose stop ~3 daily ranges below entry; break-even stop (entry +0.1%) once up >= max(0.5%, 1/4 daily range); up >= 1%: stop at half the gain; trailing stop 1.5 daily ranges behind the high once up > 1 daily range. Checked every minute.
- **After an exit:** the stock stays watched; within 6 hours it can be re-entered only at a deep pullback (momentum on, within 1 ATR of VWAP; kind "re-entry (deep pullback)"), at most once per day, and only after a new session high above the high at the exit (`state["exit_high"]`, `state["reentered"]`). A rejected buy or an extended pick: that stock rests 1 hour (`state["backoff"]`).
- **Day's gains protected:** day total = realized this cycle + open positions (logged `learn_equity` every 5 min). Best >= $2 and half given back -> no new buys until the next cycle (`buys_stopped`); config `management.learn_protect_min_usd` / `learn_protect_giveback`.
- **Time windows** (entry time, NY): premarket 4-9:30, open 9:30-10, morning 10-11:30, midday 11:30-1:30, afternoon 1:30-4, afterhours 4-8, overnight 8-4. A window with >= 20 trades and a net loss allows new buys only while < 3 positions are open (`buys_limited`). Currently only the afternoon is limited.
- **Friday:** no buys after 2:30 pm ET; sell everything from 3:50 pm ET.
- **Shadow trades (r67, `learnshadow.py`):** every 5 min a virtual entry for each active momentum stock (open file `learn_shadow_open.json`, closed `learn_shadow.jsonl`), scored each minute under the live rule + 12 exits, spread charged, 4 h horizon; runs even when buys are blocked. `show` reports them.
- **Size:** 1 share until 100+ shadow trades show a positive live-rule average (r67); then `shares_per_position()`: 1 until 20 closed trades with net profit and >= half in profit; then 2 (3 at 40, 4 at 60, 5 max at 80), capped by buying power. Never adds to a position. Currently **1 share** again (83 closed, 35 in profit: fewer than half).
- **Max positions:** `learn_max_stocks` (default 15).
- **Orders:** limit only (buy +0.2%, sell -0.2%), session-marked; one batched quote request per loop; whole shares as integers; entry = Robinhood avg cost once filled (`entry_corrected`); exit = order's real fill (`order_fill` via `get_equity_orders`); unfilled sell -> position stays "selling", cancelled (`cancel_equity_order`) and resent after 5 min; never sells unheld shares; never buys a stock already held; a position must be missing on 3 fresh reads before it counts as gone.
- **Adoption:** any shares in the account not tracked are adopted; entry context rebuilt at the real fill time (`get_equity_orders` last buy) or marked approximate (half learning weight).
- **Cycle:** one trading day; the evening/overnight session before it counts toward it (`cycle_of`).
- **Learning:** two weight sets, regular (9:30-16:00) and extended hours, chosen by the trade's entry time (`trade_group`); picks use the current hours' set. File `learn_weights.json` = {"groups": {"regular", "extended"}}; a pre-r64 file is rebuilt from the trade history at trader start (reads never write). At entry, ~16 features are recorded (r62 added near_vwap and upper_range, starting at weight 0) (yesterday/premarket/overnight range+POC, VWAP vs yesterday's, SMA 20/50/150/200, support, HVN/LVN, momentum_on, pullback_to_trend, volume_rising). On close, each feature's weight moves with the % result (tanh, lr 0.5; 0.25 if approximate). Weights are used only to score picks. Entry/exit rules are fixed.
- **Claude's role:** only (1) a plain-words explanation + one lesson per closed trade, (2) review into up to 5 lessons. Lessons are informational (not fed into decisions). Claude Code first; on the 5-hour limit or any Claude Code failure (r70), API backup without web search, max $1/day (`api_backup_daily_usd`; reviews get 2000 tokens); back to Claude Code after the reset. A failed review is retried after 30 min.

## Robinhood MCP facts (learned the hard way)
- Positions come from `get_equity_positions` (paginated via `cursor`); `get_portfolio` has totals/buying power only.
- `place_equity_order` returns "submitted" with the order id (no fill price). Quantities must be `1`, not `1.0`.
- `get_equity_historicals`: `bounds` options are listed only in the description (`regular`, `extended`, `trading`, `24_5`, `24_7`, `hyper_trading`); up to 10 symbols per call.
- Rate limits (429 "throttled ... available in N seconds") are honored; portfolio/positions cached 30 s.
- The MCP session can die silently (every call times out after 30 s). r65 reconnects after 2 dead-session errors in a row (at most once a minute, saved login); events `connection_lost`, `reconnected`, `reconnect_failed`.
- Trade approvals: not required on this account (`get_trade_approval_setting`).
- Windows: file replace can fail while another process reads (`write_json` retries; heartbeat never fatal).

## Current state (end of 2026-11-09)
- 83 closed trades, net +$2.20; expenses ~$4.1. No open positions.
- Fri 11-06: 19 trades +$2.81 (best total incl. open positions ~+$8 at 3:05 pm). Mon 11-09: 64 trades -$0.61; best total incl. open ~+$10.6 at 10:50 am, realized best +$3.14 at 2:06 pm. Entries 9:30-11 am: 11 trades +$10.21; 11 am-1 pm: 23 trades -$2.20; after 1 pm: 26 trades -$7.57.
- Exits Mon: "momentum gone" 43 (-$17.43), "stalled" 20 (+$18.99). Trailing stop never activated (needs +1 daily range). Sum of best prices reached during trades: +$42; realized +$0.44.
- Plan check Mon: rules followed (cooldown, max 15); late momentum exits on EL, SWKS, RKLB, FIG, GM; RH buy retried 33 times ("can only purchase 0 shares").
- Most trusted features now: pre_poc_above_y_poc, near_support, above_sma200; volume_rising and above_sma20 negative.

## Risk controls NOT active in learning mode
Daily loss limit, drawdown limit, max trades per day/per stock, risk-% sizing (they belong to the paused strategy mode in `executor.py`/`risk.py`).

## Open decisions / next steps (user to confirm before building)
1. **Scale-up rule based on portfolio gains, not trade counts** (user's direction). Proposal: net gains = realized P&L from the trader's closed trades minus its own costs (API + Pro share). Step up one share only when net gains >= cushion = open positions (up to 15) x average price x **3%** (bad day) x extra shares; ~$36 for 2 shares at ~$80 average. Step back down when gains fall below the current size's cushion. Also require buying power for the new size. User was choosing between 3% (option 1) and another percentage (option 2). Under this rule, the trader would currently go back to 1 share.
2. Consider daily loss and drawdown limits for learning mode before any scale-up.
3. Strategy layer (written strategy, daily plan, champion/challenger evolution) once ~50 closed trades exist.
4. Watch whether the 60-min stall rule cuts winners too early (many exits are +/- a few cents).
5. Built in r60 (approved): break-even stop, day-gain protection, losing-window limit, failed-buy back-off, day-total logging. Watch next sessions: premarket/open entries now possible (first real data for those windows); whether break-even exits cut winners.
6. r61: several picks watched at once; review runaway on the API backup fixed. Watch: number of exploration buys (each pick can trigger one after 60 min).
13. r68 first live run (11-10 after hours, 77 min): day type down, defensive; 0 trades (bids unfilled, pullback wait) -> r71 fixes. Watch fill rate of bid->mid orders and number of trades per session.
12. r68: playbook built after the user's standing instruction. Watch: day-type flips, opening fills (spread caps), bid-order fill rate, policy_choice switches, defensive-mode losses vs learning value. Live trader must be restarted to run it.
11. r67 (user-approved plan): live rules frozen except bug fixes; tune exits/entries from shadow results (100+ samples, out-of-sample) and propose changes weekly via `show`, not after single sessions. Exit search 11-06..11-10 (110 entries): best possible exit +1.09%/trade, but no fixed rule positive and nothing survived a leave-one-day-out check; holding paid on rally days, fast exits on the down day -> market-direction exits.
10. 11-10 review (r66): 33 trades since r62, net -$11.12, no meaningful win; weak market (9 of 68 up at 10:30); 9 buys 10:16-10:32 on one SPY bounce (-$7.17); bought stocks flat on the day; re-entries 15 (-$4.81); extended hours 20 trades -$2.63. A SPY-below-VWAP filter would have saved only $1.16. Built A-E. Expect far fewer trades, mostly in strong-market/leader conditions.
9. 11-10 overnight (r62): 8 trades, all small "momentum gone" losses (about the spread: spreads 1-3x the 5-min move; VWAP meaningless 30-90 min into a session). Fixed in r64 (spread vs move; separate extended-hours learning).
8. Buying power (user asked to keep this in mind): not the limit on consistency so far (edge ~+0.08%/trade, 42% wins; capital fully used only at Monday's peak, $1,886, plus 33 RH rejections). From r63 every shortfall is counted: `show` / `why` "Buying power" line. Revisit once the per-trade edge is positive (then capital/size turns it into dollars).
7. r62 findings (11-06/11-09, both rally days, so early evidence): pullbacks were tiny (median 1 five-minute ATR = 0.33% vs a 5.2% daily range; 22/64 entries in the top 10% of the day's range); VWAP distance separated winners from losers; holding 60-120 min beat the old exits; re-entries after exits had too few cases to judge (now tagged to measure). Live after-hours spreads: 0.06-0.9% typical, RVLV 12%, TOL 5.6%, PCAR 2.1%.

## Code map (`trader/`)
`__main__.py` CLI, go/start/run loop, status/why/watch/report; `learnmode.py` learning-mode trader; `robinhood.py` MCP adapter;
`universe.py` lists/filters/refresh; `usage.py` Claude budget/backup; `analyst.py` Claude calls (plans, reviews, explanations);
`common.py` config/defaults/paths/logging; `brokers.py` paper broker + Result; `backtest.py` data loaders/backtests;
`executor.py`, `risk.py`, `evolve.py`, `strategy*.py`, `scanner.py`, `shadow.py`, `activity.py` strategy mode (paused);
`selftest.py` ~337 checks (`python -m trader test`).
