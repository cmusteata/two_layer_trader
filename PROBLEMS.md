What a rule is, only the global RULES.md says.

## Open problems (listed, not fixed)

The closed ones, word for word: record `chg-083`.

P4 (S1, B1, B2: evidence older than the picks) and P7 (S4, L4, X8: no research): re-run on 2026-12-22, results below, no number
changed (user).

Decided:
- **P6 (G1). Decided (user, 2026-12-22): on hold, see G0.** The gap-down setup is negative over its last 6 months
  (`rv/gd_1124.out`), which by HANDOFF.md item 1 means stop.

Open:
- **P24 (B1, B2, account guard file unreadable).** `guard.json` that exists but cannot be read counts as empty (`common.read_json`): the peak and the day's start are set to the current account value, and a saved stop (B1, B2) is lost, so setups may buy again without `resume`. `common.write_json`, used for `guard.json`, `money.json` and other files too, writes in place as a last resort when the swap stays locked: killed in that moment, the file is cut off. Not fixed in r164, a fix is proposed after it (user, 2026-12-23: listed as an open problem). Until then: after a crash or a full disk, check the peak and the stops in the status.
- **P31 (O6, L1, a gap-down buy cut off by a kill does not keep its place among the picks).** Not possible today: the gap-down setup is on hold (G0) and sends no buys. **The hold on gap-down must not be lifted before P31 is fixed.** Example: the trader is killed while the first gap-down order of the day is out. After the restart the position is there and its order is looked up, but the stock is missing in the day's list of picks (`gd`, `bought`): it is written there only after the buy has returned, for the sell-off before the order goes out. The count starts at 0 again, and three more are bought: 4 gap-down picks instead of at most 3 (L1). Until r163 it was worse: the shares became manual. Listed as an open problem (user, 2026-12-23), fixed in a later build. Trace in the journal, should gap-down ever buy before that: after a second `started` on the same day, `gapdown_skip` with "already held (gapdown)", and more than 3 gap-down buys that day. **Also to be fixed before the hold is lifted (older than r166; user, 2026-12-24):** a buy sent at 9:35 or later that is not filled on the next loop is taken for a dip order: it is cancelled after seconds and a second buy of the same stock is sent, again and again until 9:38. O4 gives it 10 minutes. Example: G1 is bought at 9:35:00 and not filled at 9:35:05: cancelled, and bought a second time. Trace in the journal, same stock and day: `buy_unfilled` with "dip order not filled by the cut-off" for an order sent at 9:35 or later, then another `ORDER sent` with `side` buy.
- **P33 (L5, O2, a buy waiting for room is cut or skipped).** O2: a buy held back by a sale that makes room stays the same pick on the next loop. The trader waits only 20 seconds. If the sale is still open after that, the buy goes on with the cash there is (S3): fewer shares, or no share and the next pick is tried. Example: the pick L1 needs cash for 10 shares, there is cash for 4; the sale of A that makes room is not filled after 20 seconds; L1 is bought with 4 shares and stays at 4 when A is sold. Up to r163 the same with one stock to sell; with a second one, that was sold too, which L5 no longer allows. Listed as an open problem (user, 2026-12-23), fixed in a later build. Until then: the status shows a smaller pick. Trace in the journal, same day: `room_made`, then, before that sale is filled (`TRADE closed` of the stock sold), `ORDER sent` with `side` buy and a smaller `qty` than its `size` says, or `buy_skipped_cash`.
- **P40 (O10, less than 1 share in the account).** With less than 1 share of a stock in the account, `close` never ends, and the setups don't run meanwhile. Not fixed now (user, 2026-12-30: listed as an open problem).
- **P41 (B5).** Shares moved in or out without cash don't happen (user, 2026-12-30), B5 doesn't cover them.
- **P42 (X4, X10).** A known average cost that later changes to $0 has never happened; no rule says whether the old stop then ends (user, 2026-12-30: no rule, no case).
- **P43 (L4).** L4 doesn't say which account value the ceilings count from; the code sets them at the start of the trader and after an answered deposit or withdrawal (user, 2026-12-30: no change in r174).
- **P44 (B1, B2, a split read halfway).** If the number of shares and the price are read on different sides of a split and the 5-minute breaker check falls in that moment, a false peak is saved (user, 2026-12-30: no change in r174).
- **P45 (B5, X10, a reverse split with cash for a fraction).** 15 shares at $20 become 1 share at $200 and $100 cash: the total cost falls, so it counts as a sale and the status asks "withdrawal?" (user, 2026-12-30: no change in r174).
- **P46 (B5, bought and sold between two checks).** A stock bought and sold again between two checks of the money shows no change in shares, so its loss or gain of 1% of the account or more looks like a withdrawal or a deposit. Seen only in a made-up story (user, 2026-12-30: no change in r174).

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
