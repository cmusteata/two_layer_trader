What a rule is, only the global RULES.md says.

- Code is in `trader/`.

## Size and position limits

| ID | Code |
|---|---|
| S1 | `setups.SLOTS`, `learnmode._setup_want`, `_trading_equity` (the whole account) |
| S2 | `setups.pick_qty` |
| S3 | `learnmode._buy_now` |
| S4 | `learnmode._setup_want` (`slot_lock`), set in `_buy_checked`, `selloff._buy_picks`; cleared also in `_adopt`, `_slot_not_bought` |
| S6 | `robinhood._read_account`, `_settle`, `account_ok`, `learnmode._account_ready` |
| S7 | `robinhood.cash_figure`, `_read_account`, `cash`, `account_ok`, `learnmode._setup_want`, `_buy_now` |
| L1 | `gapdown.N_PICKS`, `selloff.N_PICKS` |
| L2 | no limit in code (`setups.MAX_OPEN` is only a note for choosing the slot) |
| L3 | `selloff.run`, `learnmode._gapdown` |
| L4 | `learnmode._setup_cap` |
| L5 | `learnmode._make_room` |

## Sell-off setup: signal, picks, entry

| ID | Code |
|---|---|
| E1 | `selloff.market_ok`, `selloff.run` |
| E2 | `selloff.yahoo_liquid`, `gapdown.pool` |
| E3 | `selloff.all_day_filter`, `all_day_ok` |
| E4 | `selloff.picks`, `beta_order` |
| E5 | `selloff.MIN_COVERAGE`, `QUOTE_KEEP_S`, `_read_missing`; `gapdown` 90% only |
| E6 | `selloff.BUY_FROM`, `BUY_UNTIL`, `FRESH_S`, `_fresh_price`, `_buying_over`, `learnmode._buy_too_late` |

## Gap-down setup: signal, picks, entry

| ID | Code |
|---|---|
| G0 | `setups.ON_HOLD`, `setups.enabled` |
| G1 | `gapdown.market_ok`, `learnmode._gapdown` |
| G2 | `gapdown.avg_range_pct`, `volatile`, `yahoo_ranges` |
| G3 | `gapdown.STOCK_GAP_MAX` |
| G4 | `gapdown.picks` |
| G5 | `gapdown.entry_due`, `ENTRY_UNTIL` |

## Orders (both setups)

| ID | Code |
|---|---|
| O1 | `learnmode._buy_now`, `SPREAD_CAP` in both setups |
| O2 | `learnmode._buy_now`, `_watch_buys`, `_buy_ended`, `selloff.run`, `reopen` |
| O6 | `robinhood.find_order`, `order_status`, `learnmode._look_up_orders`, `_look_up_sale`, `_orders_open`, `_sell` |
| O3 | `learnmode.tick`, `_start_cancel`, `_cancel_buy` |
| O4 | `learnmode._drop_unfilled`, `_cancel_buy` |
| O5 | `learnmode._sell`, `_sell_wait`, `_tell_states`, `robinhood.OPEN_ORDER`, `ENDED_ORDER` |
| O9 | `learnmode._load_state`, `_save`, `_write_whole`, `_set_aside`, `_buy_checked` |
| O10 | `learnmode._close_all` |

## Exits and stops

| ID | Code |
|---|---|
| X1 | `selloff.exit_reason`, `days_held` |
| X2 | `selloff.extend`, `exit_reason`, `setups._SellOff.exit`, `shadowhold.replay` |
| X3 | `selloff.exit_reason`, `setups._SellOff.exit`, `shadowhold.replay` |
| X4 | `selloff.STOP_PCT`, `stop_px`, `stopped` |
| X5 | `selloff.run` |
| X6 | `gapdown.exit_reason`, `SELL_HM` |
| X7 | `gapdown.EMERG_PCT` |
| X8 | `learnmode.friday_rule`, `tick` |
| X9 | `learnmode._adopt`, `tick` |
| X10 | `learnmode._sync_position`, `ADOPT_AFTER_SELL_S` |
| X11 | `learnmode._sell` (`sale_due`, `sale_try`), `_missed_sales`, `setups._SellOff.exit` |
| X12 | `learnmode._sell`, `tick` |

## Crash breakers and hours

| ID | Code |
|---|---|
| B1 | `learnmode._guard_ok`, `_trading_equity` |
| B2 | `learnmode._guard_ok` |
| B3 | `learnmode.GUARD_CONFIRM_S` |
| B5 | `money.py`, `learnmode._guard_ok`, `__main__.cmd_report` |
| B6 | `learnmode` |
| H1 | `selloff.run`, `learnmode._gapdown` |
| H2 | `setups._SellOff.exit` |
| H3 | `common.HOLIDAYS`, `EARLY_CLOSE`, `close_clock` |

## For the next builder: orders, shares, state file (O5, O6, O9, X10; before r173: `chg-handoff-1226`, `chg-r164-2`)
- Every order: `_new_order`, `_save`, `_send`. A buy's position is saved before the order goes out and taken back if it was refused.
- No answer: `unsure` (in the position, or in `selling`). `_orders_open` then stops every buy. `_find` asks `robinhood.find_order`: by number, else by stock, side,
  shares, limit and 60 seconds. Not in the list 20 seconds after the error: nonexistent, like a refusal; its shares are there: a pick.
- A late order after that is no longer followed (user, r173): its shares become a sell-off position, bought that day (X9), an open one ends with its day.
- `_sell` sends nothing while a buy of that stock is open or unanswered: the buy is cancelled first (`_start_cancel`, `_cancel_buys`, `_buy_ended`).
- Order states: only `robinhood.OPEN_ORDER` and `ENDED_ORDER`. A state in neither: not ended, and no buys.
- `_sync_position`: Robinhood's number and cost (X10); 10 minutes after an own fill the order counts (`ADOPT_AFTER_SELL_S`). A split: same total cost, other number.
- `missing`, `missing_at`: new readings without the shares (`_gone`, X12); read positions there by `_read_positions`, for a sale without an answer also by `_shares_now`.
- O2: `_watch_buys` looks up an answered buy without shares. E6: `_buy_too_late` before each order, `selloff._buying_over` ends the day. State `so`: `spy_day`, `waiting`.
- State file: only `_load_state`, `_save`, `_write_whole`. `learn_state.copy.json` is the copy, `*.unreadable-*.json` were set aside.
- After an order nothing is bought and no peak is set until cash and positions both show it (S6, `fact-032`).

## Robinhood traps
- Rate limit: about 15 requests at once, then 0.6 a second (estimate); the quotes at 15:50 hit it (`fact-031`). Answers over 1 MB are rejected (`fact-001`).
- After a fill, positions and cash lag some seconds (`fact-017`). Only `cash` is the cash, not `buying_power` (`fact-030`).
- Daily bars come late: for the latest day use 5-minute bars (`fact-014`). Quantities are `1`, not `1.0` (`fact-044`).
- The session can die silently: every call times out (`fact-003`). Replies can break their own schema (`fact-031`).
