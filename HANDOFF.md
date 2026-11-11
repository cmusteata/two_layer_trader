# Two-Layer Trader: Handoff (version 2026.11.11-r82)

Kept up to date in the repository after every build (see CLAUDE.md). To start a new conversation: share the repository (or attach its code) and this file.

## Working agreement
See CLAUDE.md: short replies; improve the trader autonomously (analyse, decide, build, test, ship without asking; standing instruction 2026-11-10); never switch trading off; batched builds; tests before every commit; never place/cancel orders; restart the trader only when the user asks (then commit first and verify the running version).
Updating: Claude Code edits the repository in place; the trader is restarted with:
`python -m trader restart` (r76; `go` was renamed: `start`, `restart`, `stop`).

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
`start` (always live, Claude Code first, API backup; no options; refuses if one is running), `restart` (stop + start; after a build), `stop`, `python -m trader` (status), `watch` (live feed),
`why` (today: picks, buys by kind, exits by reason, failed orders), `macro` (r73: fresh read-only macro reading; r74: retries, falls back to the trader's last saved reading if Robinhood is unreachable: each indicator's vote, score, day type it points to alone and with fresh breadth, trader's day type, today's logged readings), `show [YYYY-MM-DD]` (what was learned this cycle vs the previous one: results, weight changes, signal results, new lessons, plan check), `stop`, `report`, `lessons`, `bars --live` (read-only Robinhood bars check). `macro` also shows the MAG7 names and their score (r82).

## Standing instruction (2026-11-10)
Improve the trader on my own: analyse, decide, build, ship without asking. Trade every day and every session; never add rules that switch trading off; manage risk by size, positions, stops, order type, context exits.

## The playbook (r68, `trader/playbook.py`, default `exit_mode: policy`)
- **Day type** every 5 min: breadth (share of watched stocks above yesterday's close; premarket = gapping up) + SPY day %: up (>=55%, SPY>=0) / down (<=40% or SPY<=-0.3%) / neutral; 2 readings to change (`state["daytype"]`, event `day_type`).
- **Macro (r69, `macro.py`):** SPY/QQQ/IWM, RSP-SPY, HYG, XLY-XLP, IEF/SHY/TLT (10Y/2Y proxies; IEF <= -0.3% = yield spike), VIX (index), BTC (crypto), USO (recorded) -> score [-1,+1]; day type: macro <= -0.5 -> down, >= +0.5 with breadth >= 45% -> up; premarket without breadth -> macro decides. `state["macro"]`, event `macro`.
- **MAG7 (r82, `MC.MAG7`, `MC.mag7_score`, `MC.mag7_shocks`):** AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA fetched with the macro ETFs (one request, every 5 min). Own score = average vote (+1 > +0.3% on the day, -1 < -0.3%, flat 0; 4+ priced) in `state["mag7"]`; a name moving >= 1.5 points within 15 min logs `mag7_shock` (11-11 after 18:00: NVDA -4.8% on news). Recorded next to macro on `macro`, `day_type`, `open_tier`, reopen events and every shadow trade (`info.mag7`, plus `info.roll`), so both scores are compared by context. **Not used in decisions yet.**
- **Modes:** full = regular hours on up/neutral days (max 15 positions); defensive = down days and all extended hours (max 3, tightest spreads, momentum alone is enough to enter, entries at the bid then the midpoint, cancelled after 1/3 min in total, fast exits). Giving back half the day's best -> max 3 (never 0).
- **Opening (up/neutral):** 9:20-9:29 premarket starters (3 strongest gappers >=1%, active, spread<=0.5%). **Opening tiers by the macro signal's strength (r80, `PB.open_tier`, event `open_tier`; premarket reading 9:00-9:29 in `state["open_macro"]`):** strong = premarket >= +0.6 and now >= +0.3 (not a down day); riskoff = premarket or now <= -0.5 -> no opening setups and regular-hours buys wait until QQQ holds 30 min above its session low and >= 0.1% above it (`PB.stabilized`, events `buy_waiting`/`stabilized`; extended hours unaffected); normal = breakouts only. **Strong tier (r79/r80):** 9:30-10:30 buy a gapper's opening dip (>= 0.5% under its 9:30 price) once it bounces 0.3% off the low and is still <= 9:30 price +0.2%; stop 0.5% under the dip low (kind `dip`). 9:30-9:45 record ranges (r79: 15 min, was 5); 9:45-11:00 breakout above range high -> buy at the ask, stop range low (max -3%) (`state["orb"]`).
- **Exits are signals only (user, 11-11; r79): no time limits** (patient 120 min, fast/fast_ext 60 min and the 15:55 sale are gone). Every policy: **profit lock** (best gain >= 2% -> stop entry +0.2%; >= 3% -> keep 70% of the best gain) and the **rollover trail**: QQQ rallied >= 0.3% above its first regular-hours price then fell >= 0.25% off its high (`state["roll"]`, events `rollover`/`rollover_over`) -> trades up >= 0.5% trail 0.5% under the price; new momentum entries use fast instead of patient. Policies: patient (judge 15 min: cut<=-0.5% / trail 1%; -1% emergency), fast (1 min, -0.2%, trail 0.5%), fast_ext (3 min, cut at a loss, trail 0.1%), hold_close (name kept: structural stop + lock + rollover, held overnight if no signal; Friday flat rule still applies). Defaults: momentum->patient, defensive->fast/fast_ext, opening/dip->hold_close. Day turns down: patient->fast, hold_close->patient.
- **Futures reopen 18:00 ET (r81, `PB.reopen`, `state["reopen"]`, events `reopen_dip`/`reopen_reclaimed`/`reopen_stabilized`/`reopen_calm`):** QQQ's 17:50-17:59 price is the reference; from 18:00 new buys wait until QQQ dips >= 0.1% and reclaims the reference (fake dip), or holds 30 min above its post-18:00 low, or 15 min pass without a dip. Evidence 10-29..11-10: reclaimed by 19:00 on 4 evenings, kept drifting on 2 risk-on evenings (11-03, 11-04). No futures quotes via the MCP (QQQ stands in). Open positions keep their exits.
- **Re-entry (r79):** after a winning exit the stock may be re-entered the same day on a pullback (momentum on, within 1 ATR of VWAP), no new high needed; after a losing exit the old rule stands (once a day, new high first).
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
- r75: a failed reconnect logs `network` (PC offline / DNS / Robinhood not answering / login failed).
- Rate limits (429 "throttled ... available in N seconds") are honored; portfolio/positions cached 30 s.
- The MCP session can die silently (every call times out after 30 s). r65 reconnects after 2 dead-session errors in a row (at most once a minute, saved login); events `connection_lost`, `reconnected`, `reconnect_failed`.
- Trade approvals: not required on this account (`get_trade_approval_setting`).
- Windows: file replace can fail while another process reads (`write_json` retries; heartbeat never fatal).

## Current state (2026-11-11 evening; r82 running, restarted by Claude at the user's request)
- 11-11 evening: 6 pm reopen, QQQ ref 684.68, low 682.73 (-0.28%), buys resumed. Rebuilt 17:55 macro on 7 evenings did NOT predict fake reopen dips (3 of 4 reclaimed evenings were risk-off; 2 of 3 strong risk-on evenings drifted) -> r81 stays macro-independent. MAG7 at ~19:00: -0.14 (NVDA -4.81%, META -2.48%, MSFT -2.35%; AAPL/GOOGL/TSLA +2-3%); macro +0.14 mixed.
- 11-11 after hours: Robinhood API returned 502 errors from ~5:30 pm; an MSTR sell failed for 5 min (-$2.19). Today 86 trades, realized +$3.91; 206 closed overall, net -$6.21.
- 11-11 session (8 pm-4 pm, up day, macro risk-on): 83 trades +$6.43; open profit peaked +$18.39 at 12:56 pm, ~$12 melted after QQQ rolled over (~2 pm). By window: overnight 41 trades -$0.97 (spread), premarket +$0.50, 9:30-10 -$5.19 (6 breakouts stopped in the opening dip; ORCL/COIN/NVDA later +$2.7-4.7), 10-14 +$12.51 (120-min exits near their best), after 2 pm late patient entries -$3.30. ARM +$9.85 (best +$14.66 at 12:55, held to 15:55). Replays on 5-min bars: QQQ-rollover exit -> open positions +$7.52 -> +$13.6 (ARM +$12.37); a 1.5% / 2xATR trail shakes ARM out at +$2-3; "keep 50% once +1.5%" cut the day's winners from +$18.35 to +$7.91 (hence the 2%/3% thresholds). Shadow 11-11 (169): 10-11:30 entries best (hold 120m +0.72%), 9:30-10 negative under every rule (n=32), afternoon negative (n=5), overnight/premarket hold-to-close best (+0.35/+0.48%).
- Opening replays 10-29..11-11 (gappers >= 1%, r79 dip rule, held to close/stop): premarket macro >= +0.6 days 11-03/04/06/09/11 all positive (+0.76/+0.56/+2.01/+2.46/+0.19%/trade); 11-02 (premarket +0.2, +0.6 only at the open, faded to 0 by 13:45) -1.09%, 13/15 stopped; risk-off opens 10-30 -0.84%, 11-05 -1.18%; waiting to 10:00 helped risk-off days, hurt strong ones. 11-10 (macro -1.0 all day): live entries 9:45-10:32 nearly all lost; QQQ low 12:45. 11-09 (macro +1.0): 10:00 entries +$10.
- 168+ closed trades before 11-11, net about -$12.5; Claude expenses ~$5.24. Size 1 share. 3 positions open at restart. 122+ shadow trades.
- r71 first evening (11-10 7:36-8:52 pm ET): 6 trades +$0.72, worst -0.09%; bid->midpoint entries filled below the recorded price; fast_ext cut losers within 3 min.
- 11-11 overnight/premarket: realized -$2.37 by 8:45 am. 5:50-6:53 am ET the PC's Wi-Fi was offline (adapter roam; positions unmanaged for an hour; user advised: Ethernet or low Wi-Fi roaming aggressiveness). 8:40 am Robinhood closed an 11.7-h session; reconnected at once. No 429/permission errors since 11-05.
- 11-06: 19 trades +$2.81 (rally). 11-09: 64 trades -$0.61 (rally; 9:30-11 entries +$10.21, after 1 pm -$7.57). 11-10: 37 trades -$12.32 (down day; 28 closed by 6 pm: 2 winners, 25 "momentum gone" exits), mostly before r66-r68 took effect.
- Shadow thresholds: 100+ with a positive live-rule average before size can rise; 50+ per context before exit self-tuning switches.
- Most trusted features (regular): above_sma200, pre_poc_above_y_poc, inside_lvn; least: volume_rising, near_vwap.

## Risk controls NOT active in learning mode
Daily loss limit, drawdown limit, max trades per day/per stock, risk-% sizing (they belong to the paused strategy mode in `executor.py`/`risk.py`).

## Open items (decided by Claude from data; see standing instruction)
1. **Scale-up rule on net gains** (user's direction): step up one share only when net gains (realized minus Claude costs) >= open positions x average price x 3% x extra shares; step down below the cushion; needs buying power. Not built; net gains are negative, so it would hold 1 share anyway. Decide once shadow results are positive.
2. **Daily loss / drawdown limits** for learning mode: if built, they must cut size or positions, never stop trading.
3. **Check r79 from data:** dip buys vs breakouts at the open (shadow kinds `dip`/`orb`), `profit lock` exits (kept vs best), rollover events and what the trail kept, re-entries after winning exits, positions now held overnight (no 15:55 sale). r82: compare MAG7 vs macro by context (opening tier, reopen outcome, rollover, shadow results by `info.mag7`); decide after 20+ sessions whether MAG7 joins the day type / tiers / rollover, and whether a `mag7_shock` should tighten stops. r80 tiers: check `open_tier` days vs outcomes (n=6 strong-type days so far; candidate: a macro fade of >= 0.4 from the day's best as a second rollover signal, seen on 11-02 only). Add shadow rules for the lock thresholds (2/3%, keep 70%) and rollover settings (0.25%/0.5%) so they are tuned on 100+ samples, not one day.
4. **Watch the r68-r71 playbook:** bid->midpoint fill rate and trades per session (r71); day-type flips; opening fills (spread caps); policy_choice switches; defensive-mode losses vs learning value.
5. **Tuning cadence (r67):** tune entries/exits from shadow results (100+ samples, out-of-sample, leave-one-day-out), reported via `show`, not from single sessions. Exit search 11-06..11-10 (110 entries): best possible exit +1.09%/trade, no fixed rule robust; holding paid on rally days, fast exits on the down day.
6. **Strategy layer** (written strategy, daily plan, champion/challenger) once shadow + live data show a positive edge.
7. **Buying power:** not the constraint yet (counted in `show`/`why`); revisit when the per-trade edge is positive.

## Evidence log (past findings that shaped the rules)
- r62 (11-06/11-09): pullbacks tiny (median 0.33% vs 5.2% daily range); VWAP distance separated winners/losers; holding 60-120 min beat old exits. After-hours spreads 0.06-0.9% typical, some 2-12%.
- r64 (11-10 overnight): 8 small losses about the spread (spreads 1-3x the 5-min move) -> spread vs ATR rule, separate extended-hours learning.
- r66 (11-10 review): 33 trades -$11.12; 9 buys on one SPY bounce (-$7.17); stocks flat on the day; 15 re-entries -$4.81 -> leaders only, pacing, weak-market limit, stricter re-entries.

## Code map (`trader/`)
`__main__.py` CLI, start/restart/run loop, status/why/watch/report; `learnmode.py` learning-mode trader; `robinhood.py` MCP adapter;
`universe.py` lists/filters/refresh; `usage.py` Claude budget/backup; `analyst.py` Claude calls (plans, reviews, explanations);
`common.py` config/defaults/paths/logging; `brokers.py` paper broker + Result; `backtest.py` data loaders/backtests;
`executor.py`, `risk.py`, `evolve.py`, `strategy*.py`, `scanner.py`, `shadow.py`, `activity.py` strategy mode (paused);
`selftest.py` ~337 checks (`python -m trader test`).
