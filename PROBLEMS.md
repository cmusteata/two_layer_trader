What a rule is, only the global RULES.md says.

## Open problems (listed, not fixed)

The closed ones, word for word: records `chg-083` and `chg-085` (P33, P43).

P4 (S1, B1, B2: evidence older than the picks) and P7 (S4, L4, X8: no research): re-run on 2026-12-22, results below, no number
changed (user).

Decided:
- **P6 (G1). Decided (user, 2026-12-22): on hold, see G0.** The gap-down setup is negative over its last 6 months
  (`rv/gd_1124.out`), which by HANDOFF.md item 1 means stop.

Open:
- **P24 (B1, B2, account guard file unreadable).** `guard.json` that exists but cannot be read counts as empty (`common.read_json`): the peak and the day's start are set to the current account value, and a saved stop (B1, B2) is lost, so setups may buy again without `resume`. `common.write_json`, used for `guard.json`, `money.json` and other files too, writes in place as a last resort when the swap stays locked: killed in that moment, the file is cut off. Not fixed in r164, a fix is proposed after it (user, 2026-12-23: listed as an open problem). Until then: after a crash or a full disk, check the peak and the stops in the status.
- **P31 (O6, L1, a gap-down buy cut off by a kill does not keep its place among the picks).** Not possible today: the gap-down setup is on hold (G0) and sends no buys. **The hold on gap-down must not be lifted before P31 is fixed.** Example: the trader is killed while the first gap-down order of the day is out. After the restart the position is there and its order is looked up, but the stock is missing in the day's list of picks (`gd`, `bought`): it is written there only after the buy has returned, for the sell-off before the order goes out. The count starts at 0 again, and three more are bought: 4 gap-down picks instead of at most 3 (L1). Until r163 it was worse: the shares became manual. Listed as an open problem (user, 2026-12-23), fixed in a later build. Trace in the journal, should gap-down ever buy before that: after a second `started` on the same day, `gapdown_skip` with "already held (gapdown)", and more than 3 gap-down buys that day. **Also to be fixed before the hold is lifted (older than r166; user, 2026-12-24):** a buy sent at 9:35 or later that is not filled on the next loop is taken for a dip order: it is cancelled after seconds and a second buy of the same stock is sent, again and again until 9:38. O4 gives it 10 minutes. Example: G1 is bought at 9:35:00 and not filled at 9:35:05: cancelled, and bought a second time. Trace in the journal, same stock and day: `buy_unfilled` with "dip order not filled by the cut-off" for an order sent at 9:35 or later, then another `ORDER sent` with `side` buy.
- **P40 (O10, less than 1 share in the account).** With less than 1 share of a stock in the account, `close` never ends, and the setups don't run meanwhile. Not fixed now (user, 2026-12-30: listed as an open problem).
- **P41 (B5).** Shares moved in or out without cash don't happen (user, 2026-12-30), B5 doesn't cover them.
- **P42 (X4, X10).** A known average cost that later changes to $0 has never happened; no rule says whether the old stop then ends (user, 2026-12-30: no rule, no case).
- **P44 (B1, B2, a split read halfway).** If the number of shares and the price are read on different sides of a split and the 5-minute breaker check falls in that moment, a false peak is saved (user, 2026-12-30: no change in r174).
- **P45 (B5, X10, a reverse split with cash for a fraction).** 15 shares at $20 become 1 share at $200 and $100 cash: the total cost falls, so it counts as a sale and the status asks "withdrawal?" (user, 2026-12-30: no change in r174).
- **P46 (B5, bought and sold between two checks).** A stock bought and sold again between two checks of the money shows no change in shares, so its loss or gain of 1% of the account or more looks like a withdrawal or a deposit. Seen only in a made-up story (user, 2026-12-30: no change in r174).
- **P47 (S6, the money of an open buy counted as free).** The trader sometimes counts the money of a buy that is still open as free cash, against S6: after a restart, when a buy stays open for minutes, or when the cash figure is late. r175 has the fault too, there the ceilings (L4) hid it. Margin is off, so Robinhood refuses such a buy. In the 5,000 made-up stories the answer "Not enough buying power" came 7 times in 3 stories with r175 and 43 times in 8 stories with r176. Not fixed in r176, it gets its own build after it (user, 2026-12-31).
- **P48 (`shadowhold`, a part sold in the app, the rest with `close`).** If a part of a position is sold in the app and the rest with `close`, `shadowhold` follows only the one it recorded first. A research record only: no order and no position depends on it. It was so before r168 too, and stays (user, 2026-12-31: listed here). Two more old gaps: if a `close` is typed while the market is closed and the sale comes on a later day, the real sale price stays empty. A share without an average cost is not saved by `close` and not listed as open; that has not happened so far. Three more from the audit of r177, also only in the report: a share without an average cost that is sold outside the trader is taken in, and the whole sale counts as profit; a `close` whose sale gets no answer never gets its real sale price, and the report shows the entry price; a buy that is still open when `close` is typed is copied too. They stay as they are (user, 2026-12-31).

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
| L4 | ceilings 25% / 50% instead of 100% / 100% | -0.20 | -4.6 | -0.17 / -0.23 | L4 is gone since r176 (user, 2026-12-30) |
| X8 | weekend sale time, per pick, 11 days | +0.07% | 0.6 | -0.14 / +0.25 | keep, too few days |
