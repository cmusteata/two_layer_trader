# Live rules

One row per rule the live trader follows. This file is the reference: research, code, tests and live records are all
checked against it. A build that changes a live rule changes its row in the same commit (CLAUDE.md).

- **Status:** `tested` = passed on history (paired t >= 2 or the setup's own test, both halves agree); `user` = the user's
  decision, no passing test; `unproven` = tested, below the bar, live anyway; `safety` = protects against bad data or
  broken orders, not a return claim; `MISMATCH` / `untested` = see "Open problems" (P numbers) below.
- **Since:** first version with the rule. Records older than that are still compared, and marked "older than the rule".
- Research scripts are in `data/research/` (`rv/` = `data/research/review/`; results in the `.out` file next to each; not
  in git). Code is in `trader/`. Tests are checks in `trader/selftest.py`, named by their text or function.
  Every rule also has a worked example, "(example ID)", calculated by hand from its text: a changed rule needs a new one.
- Lists = `data/live/lists.jsonl` (since r160): the names in the 8:00 lists and the full loser ranking, one JSON per line.
- Journal = `data/live/journal.jsonl` (UTC). All times below are New York time. On a 13:00 close, times tied to the
  close are 3 hours earlier (15:50 -> 12:50). "Trading account" = the account without manual positions.
- No account numbers, balances or trade amounts in this file: the repository is public.

## Size and position limits

| ID | Rule | Since | Status | Research | Code | Test | Check from the records |
|---|---|---|---|---|---|---|---|
| S1 | One pick = trading account / 23 (the "slot"). Same size for both setups. | r107 | tested | `rv/size_now.py`, `rv/p4_run.py` (20 to 35 slots: same return per drawdown) | `setups.SLOTS`, `learnmode._setup_want` | "(r107) equal dollars per pick" | Buy order field `size` names the slot in dollars. Slot x 23 = the account at that time (`guard.json`, `guard_check`, `ACCOUNT_GUARD`; only the day's start is kept) |
| S2 | Shares = slot / price, whole shares, rounded DOWN, at least 1. A pick is never skipped because one share costs more than the slot. | r107 | tested | `rv/size_expensive.py`, `rv/size_cap.py` | `setups.pick_qty` | "(r107) pick size", "rounded down but an exact fit is kept" | For EVERY buy order, sent or failed: expected = floor(slot / price), min 1. The order shows `limit`, up to 0.6% above the price used, and the slot in whole dollars: try price from limit/1.006 to limit and slot +-0.50. If `qty` fits none of these, it is a mismatch |
| S3 | If cash is short, buy the whole shares it covers; skip the pick if it covers none. | r107 | safety | `rv/size_expensive.py` (same cut) | `learnmode._buy_now` | "low cash: buys only what the cash covers" | `buy_skipped_cash`; a smaller `qty` than S2 needs a cash reason: the order's `cash` (since r160) |
| S4 | While any sell-off position is open the slot is never above the size of the first buy; it may shrink and come back up to that. It is locked when the first pick of a signal is bought (or handed over, X5) and cleared when none is open. | r122, r159 | user (no measurable effect, t 0.9 without it) | `rv/p4_run.py`, `rv/p4_extra.py` | `learnmode._setup_want` (`slot_lock`) | "(r122) while sell-off positions are open" | "held at $..." in `size`; in one episode the slot is never above that of the first buy |
| S5 | Manual or transferred shares do not count in the slot. | r112 | user | none needed | `learnmode._trading_equity` | "(r112) pick size ignores manual" | Only by comparing slot x 23 with the account less manual positions |
| S6 | After any order, cash and positions are read together. Until both show the order: no new setup buy, no guard decision, no new peak. If they still do not add up 30 seconds after the order (e.g. a deposit or a trade by hand), the newest reading is used. The money of a buy that is not filled yet is not free cash, but counts in the account. | r157 | user (2026-12-22) | none needed | `robinhood._read_account`, `_settle`, `account_ok`, `learnmode._account_ready` | `r157_tests` "(S6...)" | `account_wait` (waiting), `account_unsettled` (30 seconds passed). The slot in `size` is the same for all picks of one signal unless prices moved the account |
| S7 | An account reply without the cash figure is an unknown reading: it is read again (from 2 seconds later) and no setup buy, no guard decision and no new peak comes from it. No other figure is used in its place (not the crypto or buying-power block, not another tool's). Same pick on the next loop. Stops and exits go on. Account not readable at the start: the ceilings (L4) are set from the first good reading, before any setup buy. A cash figure of $0 is a normal reading. | r162 | safety; user (2026-12-22) | none needed | `robinhood.cash_figure`, `_read_account`, `cash`, `account_ok`, `learnmode._setup_want`, `_buy_now` | `r162_tests` "(r162, S7...)" | `account_unknown`; no buy order while it lasts. A buy of 1 share where S2 gives more is a mismatch |
| L1 | At most 3 gap-down picks a day and 5 sell-off picks a signal (a handover counts as one). | r99 / r101 | tested | `rv/gd_retest.py`, `rv/so_npicks.py` | `gapdown.N_PICKS`, `selloff.N_PICKS` | "(r110) nothing bought before 9:30", "same day: gap-down buys at 9:35" | Count the day's filled or resting buys per setup |
| L2 | No limit on the number of sell-off positions open at once; only cash limits it. | r101 | tested | `rv/cap.py` | no limit in code (`setups.MAX_OPEN` is only a note for choosing the slot) | "(example L2)" | Open positions in `learn_state.json` |
| L3 | A stock already held is not bought again; the next ranked pick takes its place (except X5). | r101 | tested | `rv/two_tests.py`, `rv/gd_add_so.py` | `selloff.run`, `learnmode._gapdown` | "same day: gap-down buys at 9:35" | `selloff_skip` / `gapdown_skip` "already held" (since r160); before: compare the ranking with positions open at that time |
| L4 | Ceilings: one position and all positions together stay under `limits` (defaults 25% / 50% of the account; user setting 100% / 100%). A ceiling cuts the order; the pick is skipped if not even 1 share fits. | r105 | user (100% / 100%); 25% / 50% tested worse (t -4.6) | `rv/p4_run.py`, `rv/p4_extra.py` | `learnmode._setup_cap` | "(r105) setup buys respect the hard ceilings", "(r107) a $60 max position" | `buy_skipped_cap`, "cut to N by the account ceilings" in `size` |
| L5 | Cash short for a new pick: sell sell-off positions that are on day 4 AND in profit, largest profit first, until the pick fits. Never losers, other days or gap-down positions. | r108 | user | `rv/swap_rule.py`, `rv/day5_odds.py` (never fired at 1/23) | `learnmode._make_room` | "(r108) no cash for a new signal" | `room_made`; each stock sold was on day 4 and above its entry |

## Sell-off setup: signal, picks, entry

| ID | Rule | Since | Status | Research | Code | Test | Check from the records |
|---|---|---|---|---|---|---|---|
| E1 | Signal: from 15:50 SPY is down 1.0% or more vs the previous close. Decided once: the signal is given at the first reading with SPY at -1.0% or lower and enough of the list read (E5); after that SPY's change is not tested again that day and the buys go on until 5 are bought or it is 15:57 (E6), also after a restart. SPY above -1.0% at any look before that: no sell-off buys that day. A signal is never used on another day. | r101, r161 | tested; decided once: user (2026-12-22) | `edges.py`, `edges2.py`, `rv/so_daily.py` | `selloff.market_ok`, `selloff.run` | "signal SPY <= -1%", "SPY only -0.6%", "(r161, E1)" | `selloff_signal` / `selloff_no_signal`: `spy_day` against -1.0. One of them must exist every trading day, never both (before r161 a `selloff_no_signal` could follow the signal and end the buys). The SPY % in a later order's `why` may be above -1.0 |
| E2 | Stock list, built from 8:00: S&P 1500, 20-day average dollar volume >= $20M, last close >= $5. | r101 | tested | `rv/so_daily.py` | `selloff.yahoo_liquid`, `gapdown.pool` | "(example E2)" | `selloff_list`: count; the names and betas in Lists (since r160) |
| E3 | Only stocks Robinhood trades 24 hours. Unknown ones are asked again before the buy and skipped if still not confirmed. The same before a handover (X5): not confirmed = not handed over, sold that day (X6). | r150, r159 | user | `rv/so_24h.py` (no cost found) | `selloff.all_day_filter`, `all_day_ok` | "a stock Robinhood does not trade 24 hours (Z1)", "15:50: Z2", "(r159, E3/X5)" | `selloff_list` `not_24h`; `selloff_skip`. Handovers before r159 skipped the second check |
| E4 | Picks: the 20 biggest losers of the day in the list, ordered by 60-day beta vs SPY (at least 40 days), highest first; buy the first 5. Stocks without a beta come after them, then losers 21 and up. | r137 | tested | `rv/r137_retest.py` | `selloff.picks`, `beta_order` | "(r137) picks", "same day: gap-down buys at 9:35" | `selloff_signal` `picks_by_beta` and the order `why` (day %, beta). All losers: `selloff_ranking` in Lists (since r160); before: 20 in `selloff_beta`, only after a finished buy round |
| E5 | Rank only with quotes for at least 90% of the list, each read at most 90 seconds ago; otherwise ask for the missing ones again until 15:57. Ranked once: the order of the picks does not change after that. (The gap-down list has the 90% rule but reads the whole list again each time.) | r149, r155 | safety | `rv/dec10_replay.out` | `selloff.MIN_COVERAGE`, `QUOTE_KEEP_S`, `_read_missing`; `gapdown` 90% only | "sell-off at 15:50 with a quote batch rejected", "gap-down: with a quote batch rejected", "(r155, E5)", "(r155, E5/E6)" | `selloff_wait`, `gapdown_wait`, `selloff_missed`. Before r149: the names in the ranking must span the alphabet |
| E6 | Buy from 15:50 to 15:57, the whole pick at once, at a price read at most 10 seconds before; an older price is read again first. No price for that stock: the next pick. Nothing can be read (rate limit): no buy, same pick on the next loop. | r101, r155 | tested (at the close); price age: user | `rv/so_daily.py`, `rv/scale_in5.py` | `selloff.BUY_FROM`, `BUY_UNTIL`, `FRESH_S`, `_fresh_price` | "same day: gap-down buys at 9:35" (15:45: none), "(r155, E6)", "(r155, E4/E6)" | Time of each sell-off buy order; `selloff_skip` "no fresh price". The age of the price is not logged |

## Gap-down setup: signal, picks, entry

| ID | Rule | Since | Status | Research | Code | Test | Check from the records |
|---|---|---|---|---|---|---|---|
| G0 | The gap-down setup is ON HOLD since 2026-12-22: no list, signal or buys, whatever the config says. G1-G5 apply only when it is switched on again. Exits and stops of a gap-down position still open (X6-X8) and the handover (X5) keep working; the slot stays 1/23 (S1). It comes back only when its rolling 6 months are positive again. | r154 | user | `rv/gd_1124.out` | `setups.ON_HOLD`, `setups.enabled` | "(r154, G0)", "(r154, X6/X7)" | From r154 on: no `gapdown_list`, `gapdown_signal` or `gapdown_no_signal` and no gap-down buy; their absence is right. The `started` line shows gap-down as "ON HOLD since" (other wording up to r157) |
| G1 | Signal: SPY opens 0.5% or more under the previous close. Decided once, at the first look after 9:30. | r99, r143 | tested, P6 | `daytest.py`, `rv/gd_retest.py` | `gapdown.market_ok`, `learnmode._gapdown` | "market signal: SPY open <= -0.5% only", "(r143) SPY's gap is decided once" | `gapdown_signal` / `gapdown_no_signal`: `spy_gap` against -0.5. One of them must exist every trading day |
| G2 | Stock list, built from 8:00: S&P 1500, 20-day average (high - low) / close >= 4%, the 200 most volatile. | r99 | tested | `daytest.py`, `rv/size_expensive.py` | `gapdown.avg_range_pct`, `volatile`, `yahoo_ranges` | "20-day range from daily rows" (the 200 limit: "(example G2)") | `gapdown_list`: count and the 8 most volatile; all names in Lists (since r160) |
| G3 | A stock qualifies if it opened 3% or more under its previous close. | r103 | unproven (t 1.1 vs -2%) | `gapsweep.py`, `rv/gd_hourly.py` | `gapdown.STOCK_GAP_MAX` | "market signal: SPY open <= -0.5% only" | "gapped -x%" in the order `why` and in `gapdown_signal` `first` |
| G4 | Picks: the 3 most volatile (20-day range) that qualify, next ranked when one is held or skipped. | r99 | tested | `daytest.py`, `rv/gd_npicks.py` | `gapdown.picks` | "market signal: SPY open <= -0.5% only" | "20-day range x%" in each `why` must fall down the list; `gapdown_signal` `first` gives the first 6 |
| G5 | Entry: buy a pick once it trades 1% under its 9:30 price, or at 9:35, whichever comes first. Nothing before 9:30, nothing new after 9:38. | r110 | unproven (user's choice, t 1.1) | `rv/drop_or_time.py`, `rv/first5_rh.py`, `timing.py` | `gapdown.entry_due`, `ENTRY_UNTIL` | "(r110) nothing bought before 9:30", "buy window 9:30-9:38 only" | Order time, and "(x% vs 9:30) (9:30 price ...)" in the `why`: before 9:35 it must be -1.0% or lower |

## Orders (both setups)

| ID | Rule | Since | Status | Research | Code | Test | Check from the records |
|---|---|---|---|---|---|---|---|
| O1 | Skip a stock whose quoted spread is over 0.6%; the next ranked pick is bought. Spread unknown (no bid or ask): the quote is read once more; still unknown: skipped too. A rate limit on that second reading is not an unknown spread: same pick on the next loop (O2). | r99, r159 | safety | `rv/spread_cap.py` (no old quotes; estimate only) | `learnmode._buy_now`, `SPREAD_CAP` in both setups | "(example O1)", "(r159, O1...)" | `buy_waiting` "spread x% over 0.60%": x is over 0.60; or "spread unknown after a second reading". The spread of a stock that was bought is in its trade record (`spread_pct`) |
| O2 | A buy the broker rejects (it answers no; no answer: O6; not sent because a login is pending: like a rate limit): that stock rests 1 hour, the next pick is bought. A buy refused for rate limits, or held back by the account guard or by a sale that makes room: stop, same pick on the next loop. | r149, r155 | safety | none needed | `learnmode._buy_now`, `selloff.run` | "quotes complete: signal; the first buy (Z1, highest beta) is rate-limited" | After a throttled `ORDER FAILED` no other ticker is tried in the same loop |
| O6 | A buy order without an answer (timeout, broken connection, server error, unfamiliar error): it keeps its place among the picks (L1) and no other setup buy is sent until Robinhood's order list was read: listed, or not listed at two readings 20 seconds or more apart. Listed, or its shares are in the account: it is a pick like any other (exits, stop, O3, O4). Listed as rejected, or cancelled with nothing filled: not bought. Still not listed 2 minutes or more after the error (it may arrive late), and no shares in a new account reading: not bought. Not bought: that stock rests 1 hour and the next pick takes its place. The order is looked for 15 minutes more: there after all and not filled, it is cancelled. Its order = same stock, quantity and limit, sent at that time and not placed by the user; the user's own orders are never counted or cancelled. Not found out within 90 seconds: the user is told, the other picks are bought, its place stays taken (never a replacement) and the search goes on, also after 15:57; it ends the next day if there are no shares. Shares that arrive after all within a day are kept under the setup's exits. | r162 | safety; user (2026-12-22) | none needed | `robinhood.find_order`, `_refused`, `learnmode._look_up_orders`, `_late_orders`, `_buy_checked`, `selloff._buy_picks` | `r162_tests` "(r162, O6...)" | `ORDER UNANSWERED`, then one of `order_found`, `order_not_placed`, `order_unconfirmed` (later one of the first two); `order_late`. Filled or resting buys of one signal plus unconfirmed ones: at most 5 |
| O3 | Partly filled buy: keep what filled, cancel the rest. | r107 | safety | none needed | `learnmode.tick` | "(r107) partial fill of a setup buy" | `buy_partial` |
| O4 | Buy not filled after 10 minutes: cancelled, no trade. A gap-down dip order not filled by 9:35 is cancelled and bought at the 9:35 price. | r141 | safety | none needed | `learnmode._drop_unfilled` | "(r141)" checks | `buy_unfilled`; a sent buy with no fill and no cancel |
| O5 | Sells: limit 0.3% under the bid in regular hours; not filled in 5 minutes (60 seconds from 15:54) = cancelled and sent again. | r132 | safety | none needed | `learnmode._sell`, `_sell_wait` | "sell limit (r132)" | `sell_pending`, `sell_cancelled`; the order's `limit` against its `bid` (since r160) |

## Exits and stops

| ID | Rule | Since | Status | Research | Code | Test | Check from the records |
|---|---|---|---|---|---|---|---|
| X1 | Sell-off: sold at 15:50 or later, 5 trading days after the buy (weekends and holidays not counted). | r101 | tested | `rv/so_daily.py`, `rv/hold_curve.py` | `selloff.exit_reason`, `days_held` | "exit: -20% stop any day", "sold near the close 5 trading days after" | For every open sell-off position count the trading days from `at` / the buy order; sold on day 5 unless X2 or X3 |
| X2 | Decided ONCE, at the close of day 5 (first look from 15:50): if SPY is under its level at the buy, hold to day 10. No second look on days 6-9. Trader off at that close: decided afterwards from SPY's closing price of day 5, and a sale then follows at 15:50 on the first day back; if that price cannot be read by 15:57, sold. SPY's price unknown at 15:50 on day 5, or its level at the buy unknown: sold. | r121, r156 | tested; trader off, price unknown: user (2026-12-22) | `rv/hold_streak.py` (t 2.1), `rv/ext_recheck.py` | `selloff.extend`, `exit_reason`, `setups._SellOff.exit`, `shadowhold.replay` | "(r121) day 5 with SPY below", `x2_tests` "(X2)" | "held N trading days" in the sale's `why`: only 5 or 10 (6-9 only when the trader was off at the day-5 close). Position `so_extended` holds the decision; position `spy_entry` against SPY at 15:50 on day 5 |
| X3 | Sell-off: every position is sold at the close (from 15:50) of a day SPY is up 3% or more, from the day after the buy. | r137 | user (t 1.5) | `rv/rally_exit.py`, `rv/r137_retest.py` | `selloff.exit_reason`, `setups._SellOff.exit`, `shadowhold.replay` | "(r137) rally exit", "(r137) live wiring", `x2_tests` "(X3)" | SPY's day change at 15:50 >= +3%: all sell-off positions sold with "rally:" |
| X4 | Sell-off stop: sold when the price is 20% or more under the entry, regular hours only. | r104 | unproven (insurance) | `rv/so_daily.py`, `rv/so_vol.py` | `selloff.STOP_PCT` | "exit: -20% stop any day", "-20% stop: L2" | "stop:" sales: price against entry x 0.80. A position under it without a sale |
| X5 | Handover: a gap-down pick that is also one of the 5 sell-off picks at 15:50, and is confirmed as traded 24 hours (E3), is kept as a sell-off position: 5 days from then, stop from its real entry. | r109, r145 | unproven (user, t 1.3) | `rv/handover.py`, `rv/handover_r137.py` | `selloff.run` | "same day: gap-down buys at 9:35", "early close (11-27)" | On a day with both signals compare the lists; `handover` |
| X6 | Gap-down: sold at 15:55 the same day (before a weekend or holiday from 15:50, X8). Still unsold at 16:00: the sale goes on after hours, the stop (X7) too. | r99 | tested | `daytest.py`, `rv/time_at_risk.py` | `gapdown.exit_reason`, `SELL_HM` | "exit: held to 15:55", "held through a -7% dip", "(r159, X6, P5)" | Time of the sell order |
| X7 | Gap-down emergency stop: sold when 10% or more under the entry. No other stop. Works after hours too (X6). | r99 | tested (costs nothing, t of the gain < 1) | `rv/gd_retest.py`, `rv/gd_stop.py` | `gapdown.EMERG_PCT` | "exit: held to 15:55", "held through a -7% dip" | "emergency stop:" sales: price against entry x 0.90 |
| X8 | Before a weekend or holiday: gap-down buys stop at 15:30 and gap-down positions are sold from 15:50 instead of 15:55. Sell-off and manual positions stay. | r68, r101 | user (kept 2026-12-22), unproven (11 days, t 0.6) | `rv/p7_weekend.py` | `learnmode.friday_rule`, `tick` | "Friday flatten (15:50 and 19:45)", "weekend rule on the last trading day", "(X6/X8)" | "Friday close" sales on the last trading day before a break |
| X9 | Manual or transferred shares of a stock no setup holds: never bought or sold by a setup rule; sold only at 20% under the average cost, in regular hours. The stop price is rounded to the cent from $1 up; under $1 it keeps 4 decimals (the code does not do that yet: P19). | r111 | user; MISMATCH under $1 (P19) | none | `setups._Manual`, `learnmode.tick` | `manual_tests` | `learn_adopt`; no sale except "stop:" |
| X10 | Shares added by hand to a stock a setup holds join that position: one average cost, and the setup's exits and stop apply to all of them. Shares sold by hand: the rest stays under the setup's rules. | r90, r111 | user | none | `learnmode._sync_manual` | "shares added by hand to a sell-off position" | `position_changed`: new quantity and average; the later sale covers all shares |

## Crash breakers and hours

| ID | Rule | Since | Status | Research | Code | Test | Check from the records |
|---|---|---|---|---|---|---|---|
| B1 | Trading account 7% or more under the day's start: no setup buys for the rest of the day. Exits keep working. | r114 | safety (insurance: costs a little, t -1.4) | `rv/p4_run.py`: reached twice, 1994-2026 (`rv/pf_guard.py`, 2 years: never) | `learnmode._guard_ok` | "day breaker" | `ACCOUNT_GUARD`: `equity` / `day_start` - 1 <= -7%, and the equity must be real: compare with sales and cash just before |
| B2 | 15% or more under the peak: no setup buys until the user runs `resume`, also when the account is back above the line. | r114 | safety (insurance: costs a little if resumed within days, t -1.5 to -1.8; a lot if never resumed, t -4.3); user (kept 2026-12-22) | `rv/p4_run.py`: reached 10 times, 1994-2026, buying resumed after 1 or 5 days (`rv/pf_guard.py`, 2 years: never; it lets buying start again by itself) | `learnmode._guard_ok` | "peak breaker", "(B2)" | `ACCOUNT_GUARD`: `equity` / `peak` - 1 <= -15% |
| B3 | A breach counts only if a reading 60 seconds or more later still shows it; buys pause meanwhile. | r149 | safety | none needed | `learnmode.GUARD_CONFIRM_S` | "account guard: one low reading only pauses buys" | `guard_check` at least 60 s before `ACCOUNT_GUARD` |
| B4 | A stock the trader just sold is not taken over as a manual position for 10 minutes. | r149 | safety | none needed | `learnmode.ADOPT_AFTER_SELL_S` | "a stock sold by the trader seconds ago" | `learn_adopt` within 10 minutes of a sale of the same stock |
| B5 | Money that no trade explains (change in cash against shares bought and sold) is never shifted by the trader itself. Under 1% of the account: only recorded (from 0.1%), counts as a normal gain or loss. 1% or more, the same in three readings over at least 5 minutes with no order open: recorded, and the status asks the user: deposit, withdrawal or neither; several amounts one by one, oldest first. Until the answer the peak rises only if account - max(unanswered money together, 0) > peak, from the first reading on (unanswered money the peak already contains is left out of that sum). The day's start stays; a new day's start is the whole account. No extra stop on buys; B1 and B2 work as usual. Deposit or withdrawal: the peak and the day's start shift by the amount, except one that was set after the money moved and already contains it; the ceilings (L4) are recalculated, the journal records it, `report` adds it to the starting amount. Neither: nothing is shifted, it counts as a normal gain or loss. An answer never ends a breaker stop (B1: the next day; B2: `resume`). An old deposit or withdrawal can be recorded for `report` only: nothing is shifted. | r163 | user (2026-12-23) | none needed | `money.py`, `learnmode._guard_ok`, `__main__.cmd_report` | `r163_tests` "(r163) [C1]" to "[C43]" | `money_small`, `money_moved` (asked), `money_answer` (`peak_was`, `peak`, `start_was`, `start`), `money_recorded`, `money_error`. With `deposit` or `withdrawal`, peak and start each differ by `amount`, or less if that value was set after the money moved. No rise of the peak by unanswered money |
| H1 | Setups buy only in regular hours (9:30-16:00). | r99 | user | live and replay losses outside regular hours (HANDOFF.md) | `selloff.run`, `learnmode._gapdown` | "SPY only -0.3%: no buys", "held through after hours" | `session` and time of every buy order |
| H2 | Sell-off and manual positions are sold only in regular hours. | r101, r111 | user | none | `setups._SellOff.exit`, `_Manual.exit` | "held through after hours", "under the stop: not sold after hours" | `session` of every sale (gap-down: any session, X6) |
| H3 | No trading on NYSE holidays; on a 13:00 close the close-related times are 3 hours earlier. | r102 | safety | none needed | `common.HOLIDAYS`, `EARLY_CLOSE`, `close_clock` | `calendar_tests` | Order times on those days |

## Open problems (listed, not fixed)

Closed: P1 (X2: the code asked again on days 6-9; -0.16%/signal, `rv/ext_recheck.out`) and P10 (`shadowhold` without X3), both
fixed in r156. P2 (X6 against X8) and P3 (B2 against its research): behaviour kept by the user on 2026-12-22, texts corrected,
a test for each in r156. P11 (S2, S3, B1-B3: cash or positions up to 30 seconds old after an order): fixed in r157, rule S6.
P6: see G0. P13 (S4: the slot was locked at the second pick, not the first): fixed in r159. P12 (X2, SPY unknown on day 5) and P5
(X6, X7 after hours): behaviour kept by the user on 2026-12-22, written into the rules, tested. P15 (an order without an answer
counted as rejected) and P16 (an account reply without the cash figure counted as $0): fixed in r162, rules O6 and S7. P14 (S1, S4,
B1, B2: a deposit or withdrawal looked like a gain or a loss): fixed in r163, rule B5.

P4 (S1, B1, B2: evidence older than the picks) and P7 (S4, L4, X8: no research): re-run on 2026-12-22, results below, no number
changed (user). P8 (wrong texts) and P9 (leftover momentum events): fixed in r160.

Decided:
- **P6 (G1). Decided (user, 2026-12-22): on hold, see G0.** The gap-down setup is negative over its last 6 months
  (`rv/gd_1124.out`), which by HANDOFF.md item 1 means stop.

Open:
- **P17 (O6, L1, X1, X9, B1, B2, trader killed during the buys).** The picks of a signal are saved only at the end of a round of buys. If the
  process is killed in the middle of one, the picks bought in it are unknown after the restart and are taken over as manual positions
  (X9): no 5-day exit, no rally exit, only the stop. Then either 5 more picks are bought (killed at the first pick: 6 positions), or, from
  2 such picks on, the account guard takes them for a loss (manual shares do not count, S5) and stops the buys for the day, from 4 on
  until `resume`. Decided (user, 2026-12-22), to be built after the deposits (P14), as its own build together with P18 to P22. Until then:
  after a crash or a kill between 15:50 and 15:58, tell the audit, and check the positions and the account guard.
- **P18 (O5, X1, X2, X3, X4, X6, sell order without an answer).** A sell whose reply times out counts as failed and is tried again 5 minutes after
  the error; Robinhood's order list is not read.
  - The order did not arrive, error before 15:55: one more try before the close. Error at 15:55 or later (12:55 on an early close): the next
    try would come after 16:00. A sell-off position is sold only in regular hours, so it is kept overnight and sold at 15:50 on the next
    trading day (day 6 or 11). A rally sale (X3) is lost: the position stays until its normal exit. A stop (X4) is tried again from 9:30
    if the price is still under it. A gap-down position is sold after hours (X6).
  - The order did arrive and filled: the shares are sold, but the trade is recorded as closed outside the trader, without its price.
  - It arrived and is not filled: the trader has no order number, so it cannot cancel it or send it again at a new price (O5). It stays
    open until the close, and the second try is a second sell order for the same shares.

  Decided (user, 2026-12-22): built together with P17. Until then: `ORDER FAILED` with `side` sell and a timeout means check the position
  in the Robinhood app the same day.
- **P19 (X9, stop price under $1).** The code rounds the stop price to the cent there too (`setups._Manual.stop_px`), so the stop can be too
  high or too low. Average cost $0.57: the stop is $0.4560 by the rule, the code has $0.46, which is 19.3% under the average cost
  instead of 20%. Decided (user, 2026-12-23): fixed in the build of P17 and P18, with a test of this example.
- **P20 (L4, buy filled in part).** A buy that is filled in part counts under the ceilings only with the shares that arrived
  (`learnmode._setup_cap`), so the next pick can be too large. It should count its whole order once. Without effect while the ceilings
  are 100% / 100%, or nearly. Decided (user, 2026-12-23): fixed in the build of P17 and P18.
- **P21 (O5, text of a record).** `sell_cancelled` always says "not filled within 5 min", also from 15:54 on, when the wait is 60 seconds.
  Only the record is wrong, not the sale. Decided (user, 2026-12-23): fixed in the build of P17 and P18. Until then: take the wait from
  the times of the records.
- **P22 (O6, orders of the user).** Robinhood marks some of the user's own orders as `agentic` (seen on FUBO orders placed by hand), and
  the code skips only orders marked `user` (`robinhood.find_order`). After a buy without an answer it can therefore take an order of the user
  with the same stock, quantity and limit, sent at that time, for the trader's own, and count it or cancel it. So it is not sure that "the
  user's own orders are never counted or cancelled" (O6). Decided (user, 2026-12-23): fixed in the build of P17 and P18, by comparing order
  numbers with the trader's own records; the text of O6 is corrected in that build. Until then: after `ORDER UNANSWERED`, check in
  the Robinhood app that your own orders in that stock are untouched.
- **P23 (S5, B1, B2, B5, shares bought by hand or transferred in).** Manual shares do not count in the trading account (S5), so a
  purchase by hand of 7% or more of the account looks like a loss and stops the buys for the day (15% or more under the peak: until
  `resume`). Shares transferred in and then sold look like a gain: the money of the sale raises the peak. Not fixed in r163, no
  decision yet (user, 2026-12-23: listed as an open problem). Until then: after a purchase by hand of that size, check the account guard.

Results of P4 and P7 (`rv/p4_run.out`, `rv/p7_weekend.out`; today's sell-off picks, exits and rounding, 1994-2026, 1,074 signals;
difference in % of the account per month against the live rule, first half / second half):

| Rule | Tested instead | Difference | t | Halves | Decision |
|---|---|---|---|---|---|
| S1 | 20 to 35 slots instead of 23 | same return per drawdown | - | - | keep 23 |
| B1 | with the breaker against without | -0.01 | -1.4 | -0.01 / -0.01 | keep (insurance); reached twice at the close |
| B2 | with, buying again after 1 day, against without | -0.02 | -1.5 | -0.02 / -0.02 | keep (insurance); reached 10 times |
| B2 | with, buying again after 5 days, against without | -0.06 | -1.8 | -0.06 / -0.06 | keep |
| B2 | with, never resumed after the first stop, against without | -0.73 | -4.3 | -0.35 / -1.11 | keep; cheap only if `resume` follows |
| S4 | no slot lock | +0.002 | 0.9 | -0.001 / +0.004 | keep, unproven |
| L4 | ceilings 25% / 50% instead of 100% / 100% | -0.20 | -4.6 | -0.17 / -0.23 | keep 100% / 100% |
| X8 | weekend sale time, per pick, 11 days | +0.07% | 0.6 | -0.14 / +0.25 | keep, too few days |
