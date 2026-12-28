# Live rules

One row per rule the live trader follows. This file is the reference: research, code, tests and live records are all
checked against it. A build that changes a live rule changes its row in the same commit (CLAUDE.md).

- **Status:** `tested` = passed on history (paired t >= 2 or the setup's own test, both halves agree); `user` = the user's
  decision, no passing test; `unproven` = tested, below the bar, live anyway; `safety` = protects against bad data or
  broken orders, not a return claim; `MISMATCH` / `untested` = see "Open problems" (P numbers) in lead/RULES.md.
- All times below are New York time. On a 13:00 close, times tied to the
  close are 3 hours earlier (15:50 -> 12:50). "Trading account" = the account without manual positions.
- No account numbers, balances or trade amounts in this file: the repository is public.

## Size and position limits

| ID | Rule | Status |
|---|---|---|
| S1 | One pick = trading account / 23 (the "slot"). Same size for both setups. | tested |
| S2 | Shares = slot / price, whole shares, rounded DOWN, at least 1. A pick is never skipped because one share costs more than the slot. | tested |
| S3 | If cash is short, buy the whole shares it covers; skip the pick if it covers none. | safety |
| S4 | While any sell-off position is open the slot is never above the size of the first buy; it may shrink and come back up to that. It is locked when the first pick of a signal is bought (or handed over, X5) and cleared when none is open. | user (no measurable effect, t 0.9 without it) |
| S5 | Manual or transferred shares do not count in the slot. | user |
| S6 | After any order, cash and positions are read together. Until both show the order: no new setup buy, no guard decision, no new peak. If they still do not add up 30 seconds after the order (e.g. a deposit or a trade by hand), the newest reading is used. The money of a buy that is not filled yet is not free cash, but counts in the account. | user (2026-12-22, 2026-12-23, 2026-12-26) |
| S7 | An account reply without the cash figure is an unknown reading: it is read again (from 2 seconds later) and no setup buy, no guard decision and no new peak comes from it. No other figure is used in its place (not the crypto or buying-power block, not another tool's). Same pick on the next loop. Stops and exits go on. Account not readable at the start: the ceilings (L4) are set from the first good reading, before any setup buy. A cash figure of $0 is a normal reading. | safety; user (2026-12-22) |
| L1 | At most 3 gap-down picks a day and 5 sell-off picks a signal (a handover counts as one). | tested |
| L2 | No limit on the number of sell-off positions open at once; only cash limits it. | tested |
| L3 | A stock already held is not bought again; the next ranked pick takes its place (except X5). | tested |
| L4 | Ceilings: one position and all positions together stay under `limits` (defaults 25% / 50% of the account; user setting 100% / 100%). A ceiling cuts the order; the pick is skipped if not even 1 share fits. An open buy counts with its whole quantity, arrived shares included, once; after its rest is cancelled only the shares that arrived count. | user (100% / 100%); 25% / 50% tested worse (t -4.6) |
| L5 | Cash short for a new pick: sell sell-off positions that are on day 4 AND in profit, largest profit first, until the pick fits. Never losers, other days or gap-down positions. While a sale made for this is open or without an answer, no other stock is sold for it. | user |

## Sell-off setup: signal, picks, entry

| ID | Rule | Status |
|---|---|---|
| E1 | Signal: from 15:50 SPY is down 1.0% or more vs the previous close. Decided once: the signal is given at the first reading with SPY at -1.0% or lower and enough of the list read (E5); after that SPY's change is not tested again that day and the buys go on until 5 are bought or it is 15:57 (E6), also after a restart. SPY above -1.0% at any look before that: no sell-off buys that day. A signal is never used on another day. | tested; decided once: user (2026-12-22) |
| E2 | Stock list, built from 8:00: S&P 1500, 20-day average dollar volume >= $20M, last close >= $5. | tested |
| E3 | Only stocks Robinhood trades 24 hours. Unknown ones are asked again before the buy and skipped if still not confirmed. The same before a handover (X5): not confirmed = not handed over, sold that day (X6). | user |
| E4 | Picks: the 20 biggest losers of the day in the list, ordered by 60-day beta vs SPY (at least 40 days), highest first; buy the first 5. Stocks without a beta come after them, then losers 21 and up. | tested |
| E5 | Rank only with quotes for at least 90% of the list, each read at most 90 seconds ago; otherwise ask for the missing ones again until 15:57. Ranked once: the order of the picks does not change after that. (The gap-down list has the 90% rule but reads the whole list again each time.) | safety |
| E6 | Buy from 15:50:00 until before 15:57:00: no buy order is sent from 15:57:00 on; the time is looked at right before each order goes out. The whole pick at once, at a price read at most 10 seconds before; an older price is read again first. No price for that stock: the next pick. Nothing can be read (rate limit): no buy, same pick on the next loop. | tested (at the close); price age: user; end 15:57:00: user (2026-12-24), unproven |

## Gap-down setup: signal, picks, entry

| ID | Rule | Status |
|---|---|---|
| G0 | The gap-down setup is ON HOLD since 2026-12-22: no list, signal or buys, whatever the config says. G1-G5 apply only when it is switched on again. Exits and stops of a gap-down position still open (X6-X8) and the handover (X5) keep working; the slot stays 1/23 (S1). It comes back only when its rolling 6 months are positive again. | user |
| G1 | Signal: SPY opens 0.5% or more under the previous close. Decided once, at the first look after 9:30. | tested, P6 |
| G2 | Stock list, built from 8:00: S&P 1500, 20-day average (high - low) / close >= 4%, the 200 most volatile. | tested |
| G3 | A stock qualifies if it opened 3% or more under its previous close. | unproven (t 1.1 vs -2%) |
| G4 | Picks: the 3 most volatile (20-day range) that qualify, next ranked when one is held or skipped. | tested |
| G5 | Entry: buy a pick once it trades 1% under its 9:30 price, or at 9:35, whichever comes first. Nothing before 9:30, nothing new after 9:38. | unproven (user's choice, t 1.1) |

## Orders (both setups)

| ID | Rule | Status |
|---|---|---|
| O1 | Skip a stock whose quoted spread is over 0.6%; the next ranked pick is bought. Spread unknown (no bid or ask): the quote is read once more; still unknown: skipped too. A rate limit on that second reading is not an unknown spread: same pick on the next loop (O2). | safety |
| O2 | A buy the broker rejects (it answers no, or it answers yes and the order is then listed as rejected with nothing filled; no answer: O6, and nonexistent there counts as rejected; not sent because a login is pending: like a rate limit): that stock rests 1 hour, the next pick is bought if buying is still allowed (E6). Until the order is listed as rejected, the pick keeps its place. A buy refused for rate limits, or held back by the account guard or by a sale that makes room: stop, same pick on the next loop. | safety; accepted, then rejected: user (2026-12-24) |
| O6 | The broker acknowledges each order as open, filled, ended (also rejected) or nonexistent (not in its list 20 seconds after the error). Anything else, such as an error or no answer, is not an acknowledgement: the trader buys nothing until it has one, and the user is told once. Stops and sales go on, but never a second order in a stock before the first is filled, ended or nonexistent. What a buy filled is a position; what a sale filled is gone from it. | user (2026-12-26) |
| O3 | Partly filled buy: keep what filled, cancel the rest. The cancel is asked again until the order is listed as ended; after 90 seconds the user is told once (also for O4). Shares that still arrive belong to the position. | safety; user (2026-12-24) |
| O4 | Buy not filled after 10 minutes: cancelled, no trade. A gap-down dip order not filled by 9:35 is cancelled and bought at the 9:35 price. | safety |
| O5 | Sells: limit 0.3% under the bid in regular hours; not filled in 5 minutes (60 seconds from 15:54) = cancelled and sent again, counted from sending. Sent again only when the old order is listed as cancelled, and only for the shares not sold yet; parts sold by one or more orders are all the trader's own trades. The cancel not confirmed within 90 seconds: the user is told once, no second sale is sent, and the cancel is tried again until the order is listed as cancelled or filled. An order that Robinhood lists as `partially_filled_rest_cancelled` has ended, for buys too. The user is told the name of a state the trader does not know once. Refused by Robinhood: sent again after 5 minutes (60 seconds from 15:54). Rate limited: again as soon as the limit ends. Not sent because a login is pending: like a rate limit. | safety; refused, rate limited: user (2026-12-23) |
| O9 | The state file (`learn_state.json`) is always written as a whole and then swapped in, never written in place; after that a copy is written the same way. A setup buy goes out only when both are saved. Saving fails: the buy is not sent, a sale is, and the user is told. File unreadable or missing at the start while a copy exists: the file is set aside, never overwritten; the copy is loaded and compared with Robinhood's positions and orders; the user is told; no setup buys for the rest of that day, also after another restart. Exits and stops go on. Both unreadable, or one unreadable and the other missing: what is unreadable is set aside, never overwritten, the shares in the account are manual (X9), the user is told that their exits by day are lost, and the same stop on setup buys applies. Both missing: a fresh start, setups may buy, shares in the account are manual (X9). File readable, copy missing: a normal start, and the copy is written before the first order. | safety; user (2026-12-23) |
| O10 | `close` sells every share in the account, in every session. A buy still open or unanswered (O6) is cancelled first, as in B6; then what arrived is sold. Nothing arrived: no trade. Its place stays used. | user |

## Exits and stops

| ID | Rule | Status |
|---|---|---|
| X1 | Sell-off: sold at 15:50 or later, 5 trading days after the buy (weekends and holidays not counted). | tested |
| X2 | Decided ONCE, at the close of day 5 (first look from 15:50): if SPY is under its level at the buy, hold to day 10. No second look on days 6-9. Trader off at that close: decided afterwards from SPY's closing price of day 5, and a sale then follows at 15:50 on the first day back; if that price cannot be read by 15:57, sold. SPY's price unknown at 15:50 on day 5, or its level at the buy unknown: sold. | tested; trader off, price unknown: user (2026-12-22) |
| X3 | Sell-off: every position is sold at the close (from 15:50) of a day SPY is up 3% or more, from the day after the buy. | user (t 1.5) |
| X4 | Sell-off stop: sold when the price is 20% or more under the entry, regular hours only. | unproven (insurance) |
| X5 | Handover: a gap-down pick that is also one of the 5 sell-off picks at 15:50, and is confirmed as traded 24 hours (E3), is kept as a sell-off position: 5 days from then, stop from its real entry. | unproven (user, t 1.3) |
| X6 | Gap-down: sold at 15:55 the same day (before a weekend or holiday from 15:50, X8). Still unsold at 16:00: the sale goes on after hours, the stop (X7) too. | tested |
| X7 | Gap-down emergency stop: sold when 10% or more under the entry. No other stop. Works after hours too (X6). | tested (costs nothing, t of the gain < 1) |
| X8 | Before a weekend or holiday: gap-down buys stop at 15:30 and gap-down positions are sold from 15:50 instead of 15:55. Sell-off and manual positions stay. | user (kept 2026-12-22), unproven (11 days, t 0.6) |
| X9 | Shares of a stock no setup holds ("manual"): never bought or sold by a setup rule; sold only at 20% under the average cost, in regular hours. The stop price is rounded to the cent from $1 up; under $1 it keeps 4 decimals. | user |
| X10 | Robinhood's number of shares and average cost count. When they change, the trader takes them over at once, recalculates the stop from the new cost, keeps the other exits, and records the reason: own order, split or reverse split with the ratio, or "changed by Robinhood". For 10 minutes after an own order filled, a number that doesn't show it yet is not a change. All shares gone: X12. | user (2026-12-26) |
| X11 | A sale of a sell-off position that did not go through by the close. By day (X1, X2) or by a rally (X3): the decision stays, it is sold at 15:50 on the next trading day, whatever SPY does. By the stop (X4): sold from 9:30 on the next trading day if the price is still 20% or more under the entry; otherwise it stays under its normal rules. The user is told after the close. Gap-down: X6. | user (2026-12-23), untested |
| X12 | Shares missing when a sale is due: nothing is sent. The position ends only after 3 new account readings in a row without them; back before that: sold as due. | user |

## Crash breakers and hours

| ID | Rule | Status |
|---|---|---|
| B1 | Trading account 7% or more under the day's start: no setup buys for the rest of the day. Exits keep working. | safety (insurance: costs a little, t -1.4) |
| B2 | 15% or more under the peak: no setup buys until the user runs `resume`, also when the account is back above the line. During a `pause`, `resume` ends only that; the stop needs a second one. | safety (insurance: costs a little if resumed within days, t -1.5 to -1.8; a lot if never resumed, t -4.3); user (kept 2026-12-22) |
| B3 | A breach counts only if a reading 60 seconds or more later still shows it; buys pause meanwhile. | safety |
| B5 | Money that no trade explains (change in cash against shares bought and sold) is never shifted by the trader itself. Under 1% of the account: only recorded (from 0.1%), counts as a normal gain or loss. 1% or more, the same in three readings over at least 5 minutes with no order open: recorded, and the status asks the user: deposit, withdrawal or neither; several amounts one by one, oldest first. Until the answer the peak rises only if account - max(unanswered money together, 0) > peak, from the first reading on (unanswered money the peak already contains is left out of that sum). The day's start stays; a new day's start is the whole account. No extra stop on buys; B1 and B2 work as usual. Deposit or withdrawal: the peak and the day's start shift by the amount, except one that was set after the money moved and already contains it; the ceilings (L4) are recalculated, the journal records it, `report` adds it to the starting amount. Neither: nothing is shifted, it counts as a normal gain or loss. An answer never ends a breaker stop (B1: the next day; B2: `resume`). An old deposit or withdrawal can be recorded for `report` only: nothing is shifted. | user (2026-12-23) |
| B6 | `pause`: no buy, no sale to make room (L5). A buy still open is cancelled until listed as ended (after 90 seconds the user is told); what arrived stays a pick, else its place is free, no 1h rest (O2, O6). Exits and stops go on. Lasts until `resume`, also over a restart. | user |
| H1 | Setups buy only in regular hours (9:30-16:00). | user |
| H2 | Sell-off and manual positions are sold only in regular hours. | user |
| H3 | No trading on NYSE holidays; on a 13:00 close the close-related times are 3 hours earlier. | safety |
