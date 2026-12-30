What a rule is, only the global RULES.md says.

- **Since:** first version with the rule. Records older than that are still compared, and marked "older than the rule".
- Lists = `data/live/lists.jsonl` (since r160): the names in the 8:00 lists and the full loser ranking, one JSON per line.
- Journal = `data/live/journal.jsonl` (UTC). All times below are New York time. On a 13:00 close, times tied to the
  close are 3 hours earlier (15:50 -> 12:50).

## Size and position limits

| ID | Since | Check from the records |
|---|---|---|
| S1 | r107 | Buy order field `size` names the slot in dollars. Slot x 23 = the account at that time (`guard.json`, `guard_check`, `ACCOUNT_GUARD`; only the day's start is kept) |
| S2 | r107 | For EVERY buy order, sent or failed: expected = floor(slot / price), min 1. The order shows `limit`, up to 0.6% above the price used, and the slot in whole dollars: try price from limit/1.006 to limit and slot +-0.50. If `qty` fits none of these, it is a mismatch |
| S3 | r107 | `buy_skipped_cash`; a smaller `qty` than S2 needs a cash reason: the order's `cash` (since r160) |
| S4 | r122, r159 | "held at $..." in `size`; in one episode the slot is never above that of the first buy |
| S6 | r157, r173 | `account_wait` (waiting), `account_unsettled` (30 seconds passed). The slot in `size` is the same for all picks of one signal unless prices moved the account |
| S7 | r162 | `account_unknown`; no buy order while it lasts. A buy of 1 share where S2 gives more is a mismatch |
| L1 | r99 / r101 | Count the day's filled or resting buys per setup |
| L2 | r101 | Open positions in `learn_state.json` |
| L3 | r101 | `selloff_skip` / `gapdown_skip` "already held" (since r160); before: compare the ranking with positions open at that time |
| L4 | r105, r164 | `buy_skipped_cap`, "cut to N by the account ceilings" in `size` |
| L5 | r108, r164 | `room_made`; each stock sold was on day 4 and above its entry |

## Sell-off setup: signal, picks, entry

| ID | Since | Check from the records |
|---|---|---|
| E1 | r101, r161 | `selloff_signal` / `selloff_no_signal`: `spy_day` against -1.0. One of them must exist every trading day, never both (before r161 a `selloff_no_signal` could follow the signal and end the buys). The SPY % in a later order's `why` may be above -1.0 |
| E2 | r101 | `selloff_list`: count; the names and betas in Lists (since r160) |
| E3 | r150, r159 | `selloff_list` `not_24h`; `selloff_skip`. Handovers before r159 skipped the second check |
| E4 | r137 | `selloff_signal` `picks_by_beta` and the order `why` (day %, beta). All losers: `selloff_ranking` in Lists (since r160); before: 20 in `selloff_beta`, only after a finished buy round |
| E5 | r149, r155 | `selloff_wait`, `gapdown_wait`, `selloff_missed`. Before r149: the names in the ranking must span the alphabet |
| E6 | r101, r155, r166 | Time of each sell-off buy order; `selloff_skip` "no fresh price"; `buy_blocked` "(r166, E6)". The age of the price is not logged |

## Gap-down setup: signal, picks, entry

| ID | Since | Check from the records |
|---|---|---|
| G0 | r154 | From r154 on: no `gapdown_list`, `gapdown_signal` or `gapdown_no_signal` and no gap-down buy; their absence is right. The `started` line shows gap-down as "ON HOLD since" (other wording up to r157) |
| G1 | r99, r143 | `gapdown_signal` / `gapdown_no_signal`: `spy_gap` against -0.5. One of them must exist every trading day |
| G2 | r99 | `gapdown_list`: count and the 8 most volatile; all names in Lists (since r160) |
| G3 | r103 | "gapped -x%" in the order `why` and in `gapdown_signal` `first` |
| G4 | r99 | "20-day range x%" in each `why` must fall down the list; `gapdown_signal` `first` gives the first 6 |
| G5 | r110 | Order time, and "(x% vs 9:30) (9:30 price ...)" in the `why`: before 9:35 it must be -1.0% or lower |

## Orders (both setups)

| ID | Since | Check from the records |
|---|---|---|
| O1 | r99, r159 | `buy_waiting` "spread x% over 0.60%": x is over 0.60; or "spread unknown after a second reading". The spread of a stock that was bought is in its trade record (`spread_pct`) |
| O2 | r149, r155, r166 | After a throttled `ORDER FAILED` no other ticker is tried in the same loop; `buy_rejected` |
| O6 | r173 | `ORDER UNANSWERED`, then `order_found`, `order_not_placed` or `order_unconfirmed`; no buy between them |
| O3 | r107, r166 | `buy_partial`, `buy_cancel`, `buy_cancelled`, `order_unconfirmed` |
| O4 | r141 | `buy_unfilled`; a sent buy with no fill and no cancel |
| O5 | r132, r164 | `sell_pending`, `sell_cancelled`; the order's `limit` against its `bid` (since r160) |
| O9 | r164 | `state_unreadable`, `state_not_saved`; no setup buy later that day |
| O10 | r165 | No own buy open after `close_all_done` |

## Exits and stops

| ID | Since | Check from the records |
|---|---|---|
| X1 | r101 | For every open sell-off position count the trading days from `at` / the buy order; sold on day 5 unless X2 or X3 |
| X2 | r121, r156 | "held N trading days" in the sale's `why`: only 5 or 10 (6-9 only when the trader was off at the day-5 close). Position `so_extended` holds the decision; position `spy_entry` against SPY at 15:50 on day 5 |
| X3 | r137 | SPY's day change at 15:50 >= +3%: all sell-off positions bought before that day sold with "rally:" |
| X4 | r104 | "stop:" sales: price against entry x 0.80. A position under it without a sale |
| X5 | r109, r145 | On a day with both signals compare the lists; `handover` |
| X6 | r99 | Time of the sell order |
| X7 | r99 | "emergency stop:" sales: price against entry x 0.90 |
| X8 | r68, r101 | "Friday close" sales on the last trading day before a break |
| X9 | r174 | `learn_adopt` (`qty`, `avg_cost`, `stop` = `avg_cost` x 0.80, empty without a cost, `note`) for 1 share or more of a stock no setup holds; in the trade record `kind` "adopted", `ekind` "selloff". Bought on the day of `learn_adopt`, then sold like every sell-off position (X1 to X4, L5) |
| X10 | r90, r173 | `position_changed`, `stock_split`: new quantity and cost; no `learn_adopt` within 10 minutes of a sale of the same stock |
| X11 | r164 | `sale_missed`, then the sale at 15:50 (from 9:30 for a stop) on the next trading day |
| X12 | r165 | `sell_skipped`, then a sale or `TRADE closed` |

## Crash breakers and hours

| ID | Since | Check from the records |
|---|---|---|
| B1 | r114 | `ACCOUNT_GUARD`: `equity` / `day_start` - 1 <= -7%, and the equity must be real: compare with sales and cash just before |
| B2 | r114 | `ACCOUNT_GUARD`: `equity` / `peak` - 1 <= -15% |
| B3 | r149 | `guard_check` at least 60 s before `ACCOUNT_GUARD` |
| B5 | r163 | `money_small`, `money_moved` (asked), `money_answer` (`peak_was`, `peak`, `start_was`, `start`), `money_recorded`, `money_error`. With `deposit` or `withdrawal`, peak and start each differ by `amount`, or less if that value was set after the money moved. No rise of the peak by unanswered money |
| B6 | r165 | No buy between `paused` and `resumed` |
| H1 | r99 | `session` and time of every buy order |
| H2 | r101, r111 | `session` of every sale (gap-down: any session, X6) |
| H3 | r102 | Order times on those days |
