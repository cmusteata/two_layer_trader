# Two-Layer Trader: Handoff

A new session reads this file first, all of it. LIVE trading system, real money. Limit: 10,000 bytes; a text that leaves this file gets a record first.
Then CLAUDE.md (how we work), RULES.md only for the rule IDs you need (47 KB), and `../PLAN.md` (private: what is next, the user's decisions).
IDs such as `ev-061` are records, private, in `../records`: `python tools/records.py show ev-061`. More under "How to find the rest".

## Current state (2026-12-24)
- **r165 is live since 2026-12-24, 13:56** (CHANGELOG.md): `pause` works, `close` cancels open buys, one bad account reading ends no position.
- **r166 is built, not released** (CHANGELOG.md; P25, P26, O2, E6). Until it runs live: after `buy_partial` or `buy_unfilled` check in the Robinhood app that no
  buy is open.
- **Only the sell-off setup buys. Gap-down is ON HOLD** since r154 (RULES.md G0, `fact-026`); its exits, stops and handover keep working.
- No positions, no open orders. Last sell-off signal: 12-10. Closed trades: sell-off 29 (16 won), gap-down 16 (8 won), all modes 339.
- Fri 12-25: market closed. The Robinhood login expires on Tue 12-29 at 15:14 ET: the user logs in before.
- No order has gone out with r164 or r165 yet. After the first one, look for the event `ref_id_kept` or `ref_id_not_kept`.
- `python -m trader` (live folder) shows version, positions, login expiry and results. No account amounts in this file.

## How we work
- CLAUDE.md counts. In short: no rule change without the user; only the user starts, stops, restarts, pauses, resumes or closes the trader or touches its control
  files; no orders; a blocked command: stop and tell the user.
- Work only in the clone `trader_work/repo`, never in the live folder `two_layer_trader` (the Python `.venv` is there).
- Scripts: `gate.py` (suite on old and new code, 16 replays, records check), `audit.py` (separate audit session), `release.py` (`dev` after a PASS; `main` only
  the user), `keep.py` (cost file, backup; old copies go only after the user's `delete_ok.txt`), `records.py`. What they can't catch: `fact-034`, `fact-035`.

## Commands (`python -m trader ...`)
- Only the user: `start` (always live), `restart`, `stop`, and the next three:
- `close` cancels open buys and sells everything, at any hour, but only while the trader runs (O10); the setups go on.
- `pause` stops all buys until `resume`, also over a restart; exits and stops go on (B6).
- `resume` ends a pause; without a pause it ends a -15% stop (B2). Both on: a second `resume` for the stop.
- `money`: open questions about deposits and withdrawals (B5); `money deposit`, `withdrawal` or `neither` answers; `money record ...` counts an old one in `report` only.
- `why` (today's picks, orders, exits), `watch` (live feed), `report`, `lessons`, `show [date]`, `stats`, `bars --live`.
- `shadowhold` (sold positions followed as if kept), `rallies` (SPY +3% days; `rallies note ...`).
- `macro`, `mag7`: market readings, no effect on trades; their fallback, the trader's last reading, is out of date (`fact-016`).
- `test --price 25`: self-tests, only in the clone. `config.yaml` is the user's, never read it; defaults: `common.load_config` (`fact-041`).

## The setups in short (the rules are in RULES.md)
- **Sell-off** (`selloff.py`): list and betas from 8:00 (E2; E3: only stocks that trade 24 hours). SPY at -1% or lower from 15:50 (E1): the 5 highest betas of the
  20 biggest losers (E4), no buy order from 15:57:00 on (E6). Sold on day 5, or day 10 if SPY is under its level at the buy (X1, X2), on a SPY +3% day (X3), or at -20% (X4). Missed sale: X11.
- **Gap-down** (`gapdown.py`, on hold): G1 to G5, X6, X7; handover X5. **P31 must be fixed before the hold is lifted.**
- Size: 1/23 of the account (S1 to S4); ceilings L4; room for a new pick L5. Breakers: B1 to B3. Shares bought by hand: X9, X10; the user does not trade by hand in
  this account (2026-12-23).
- Regular hours only (H1). Evidence: in the replays of 11-06 to 11-10 extended hours lost under every exit; only the replay with premarket at 9:25 was +1.6%
  (`old-014`); live overnight 8 small losses, about the spread (`ev-002`).
- A new setup: evidence first, then module, registry (`setups.SETUPS`, `MAX_OPEN`) and self-tests; the number of slots is chosen again (`fact-021`).
- Exchange calendar in `common.py`: ends with 2027, extend it before (`fact-006`).
- **Seven rules count but are not in RULES.md yet** (`fact-054`, `chg-059`, `fact-055`): buys are limited to the ask, at most 0.6% above the price used; stops count from
  Robinhood's average cost; a position is gone only after 3 readings without it, also when no sale is due (X12 names only that case); an S&P 1500 list under 1,400 names is refused; betas
  missing for more than half of the 20 biggest losers are read once at 15:50; a stock sold for room is not bought back for 30 minutes; a stock split adjusts the position, no trade.

## For the next builder: orders, `ref_id`, state file (O5 to O9; full text: `chg-r164-2`)
- Every order: `_new_order` (own `ref_id`, never sent twice), `_save`, `_send`. A buy's position is saved before the order goes out and taken back if it was refused.
- The reply to an order proves nothing, only the order list does. `state["ref_kept"]`, set only by `_ref_seen`: missing = not known, True = kept, False = not kept, which
  wins for good. "Already used" is never a clear refusal (`_ref_used`).
- Order states: only `robinhood.OPEN_ORDER` and `ENDED_ORDER`. A state in neither counts as open.
- Position fields: `unsure`, `seek`, `selling`, `cancel`, `gone`, `sell_refused`, `sale_try`, `sale_due`, `part_sold`, `no_ref`. State: `orders`, `gave_up`, `late_sales`,
  `no_buys_day`, `tell`. What each means: `chg-r164-2`.
- Cancel of a buy, one way for pause, close, O3, O4 (r165, r166): `_start_cancel`, then `_cancel_buys` every loop (`_cancel_buy`, `_buy_ended`). `buy_cancel`: under way, also
  after `resume`; its `why`: the reason; its `late`: not filled in time (O4). `buy_over`: the buy has ended. `more`: it filled more than the account shows so far.
- Position over, buy not: `_follow_rest` moves the order to `gave_up`; `_late_arrived`, `_take_late`: late shares are the pick's again.
- O2: `_watch_buys` looks up an answered buy without shares (`watched`: last look). E6: `_buy_too_late` before each order, `selloff._buying_over` ends the day. State `so`:
  `spy_day` (SPY at the last buy round), `waiting` (for `selloff_missed`).
- `missing`, `missing_at`: new readings without the shares (`_gone`, X12); read positions there only by `_read_positions`.
- State file: only `_load_state`, `_save`, `_write_whole`. `learn_state.copy.json` is the copy, `*.unreadable-*.json` were set aside.
- After an order nothing is bought and no peak is set until cash and positions both show it (S6, `fact-032`).
- `ref_id` refused without naming it: no buys that day, and no message says why. "Duplicate order" counts as a clear refusal (`chg-049`).
- Next (user, `chg-065`): the order book in 7 steps, not one build. r165 was step 1; step 2, the random stories, is built but
  parked in the second work folder `trader_work/stories`, not in the gate; then the user decides on the rebuild. P23: no decision yet.

## Open items (the numbers stay, RULES.md names item 1; rule changes wait for the user)
1. Watch both setups live against the replays; after about 30 setup trades compare the fill cost and decide the spread cap. Re-run `data/research/review/*.py` monthly.
   **Stop a setup whose rolling 6-month result turns negative.** `ev-061`
2. Re-test the rules tuned on the same 3 years at 20 new signal days each (G3, G5, X4, X5, scale-in); revert what is negative there. `ev-058`, `fact-010`
3. Sell-off replay with the stocks removed from the S&P 1500 (survivorship). `ev-062`
4. 1-minute entry data for gap-down: re-run at 20 new signal days. `ev-063`
5. Next research: short gap-ups; premarket volume and float. `ev-064`
6. Beta picks (E4) and the +3% exit (X3, the user's exception): re-test after every 5 or so live signals; negative with t <= -2: tell the user. `ev-059`
7. Gap-down comes back only when its rolling 6 months are positive (12-22: negative), P31 is fixed and the user decides. Re-run monthly. `ev-060`
8. After each SPY +3% day: note its driver (`rallies note`); look at X3 again after 10 NEW rallies with a noted driver. Due: 2026-12-17 (+3.3%). `ev-065`
9. For the user to decide: option D (slots), pattern-day-trader status. A cap on very expensive shares: decided 12-18, no cap (`ev-054`). `ev-066`
10. Problems P23, P24, P27 to P31, P33, P34: RULES.md, "Open problems"; P35, P36: `chg-059`. Until P34 is fixed: no trading by hand in a stock with an open or unanswered order.
11. Does the trader's Claude API backup work? The user checks the balance. `fact-040`

## Robinhood traps
- Rate limit: about 15 requests at once, then 0.6 a second (estimate); the quotes at 15:50 hit it (`fact-031`). Answers over 1 MB are rejected (`fact-001`).
- After a fill, positions and cash lag some seconds (`fact-017`). Only `cash` is the cash, not `buying_power` (`fact-030`).
- Daily bars come late: for the latest day use 5-minute bars (`fact-014`). Quantities are `1`, not `1.0` (`fact-044`).
- The session can die silently: every call times out (`fact-003`). Replies can break their own schema (`fact-031`).

## How to find the rest
- `python tools/records.py find "rate limit"`: quotes = the phrase, else each word alone; 20 hits at most; `find stop "group: evidence"` searches one group. No hit: other
  words. Groups: `chg-` builds and decisions, `ev-` research, `fact-` how things work, `old-` rules no longer used.
- A build's record: `chg-r104`. Its working notes: `../reports/<build>/`.
- Code map: `fact-056`. Start with `learnmode.py` (loop, orders, exits), `setups.py`, `selloff.py`, `robinhood.py`, `money.py`, `__main__.py`.
- Research data and its weekly collector: `fact-019`. Suite and replays on a copy: `fact-037`, `chg-031`.
