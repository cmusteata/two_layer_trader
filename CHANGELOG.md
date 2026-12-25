# Changelog

Older entries (r164, r162 and before) are private records, one per build, word for word: `python tools/records.py show chg-r104`. An entry leaves this file only when it has its record.

## Agents (2026-12-25, after r166, no version change: no trading code changed): quant
- `quant`, new (user): tests one question about a setup on saved prices. The plan with its variants, costs and what counts as proven is written before any result; it writes only into its report folder. Its result is a proposal, the user decides.
- First study: gap-down only when SPY opens 1.0% or more lower (G1), 2007 to 2023: not proven. G1 stays at -0.5%, gap-down stays on hold (user).

## Agents (2026-12-25, after r166, no version change: no trading code changed): reconciler
- `reconciler`, new (user): compares what the rules say should have happened on a trading day with what the records show, one line per difference. It changes nothing. It replaces `log-analyst`, whose file stays until the next audited build because `tools/records.py` names it.
- CLAUDE.md: the rules audit names the reconciler instead of the log-analyst.

## Agents (2026-12-25, after r166, no version change: no trading code changed): analyst, keeper
- `analyst`, new (user): turns a rule into cases with expected values before any code is written, from the texts of all rules. `tester.md`: the cases come from it.
- `keeper`, new (user): looks for the cause of repeated failures in the rules first; keeps the map of rules and the list of failures. It changes nothing.
- HANDOFF.md: r166 is live.

## r166 (2026-12-24)
P25 with P26, O2 and E6 (user). What happens to a buy after it was sent, and when buying ends.
- O3, O4 (P25): the cancel of an open buy, or of its rest, is asked again until Robinhood lists the order as ended; before, it was asked once and a failure was ignored. After 90 seconds the user is told once. Same mechanism as `pause` and `close`.
- O3, O6 (P26): this goes on when the position is sold or stopped meanwhile, and after a restart. Shares that still arrive are the pick's, with their own cost, stop and exits; before, they became manual or stayed unnoticed.
- O2: a buy that is accepted and then listed as rejected with nothing filled frees its place: that stock rests 1 hour, the next pick is bought. Before, the place stayed taken. The order list is asked 10 seconds after sending, then every 20 seconds.
- E6: no sell-off buy order from 15:57:00 on (12:57:00 on a 13:00 close); the time is looked at right before each order. Before, it could be 15:58. User's decision, unproven.
- You may notice: new events `buy_rejected` and `buy_blocked` "(r166, E6)"; `buy_cancel` and `buy_cancelled` also without `pause` or `close`; a few more order list requests while a buy is open; late shares have no stop for up to about 30 seconds after the sale of the first part.
- RULES.md: P25 and P26 closed, P27 to P31 "in a later build".

## r165 (2026-12-23)
P32, P37 and P38 (user). `pause`, `close` and shares missing from one reading.
- B6, new: `pause` holds back every buy and every sale for room; before, it did nothing for the setups. A buy still open is cancelled until Robinhood lists it as ended; the same picks go on after `resume`. Both status screens show the pause.
- O10, new: `close` cancels open and unanswered buys first, then sells what arrived; before, it forgot them and recorded a trade of 0.
- X12, new: one account reading without the shares no longer ends a position when its sale is due; three new ones do. An old reading looked at again does not count.
- B2: `resume` during a pause ends only the pause; a -15% stop needs a second one.
- You may notice: a pause set before r165 counts from its first start on; `resume` from about 15:56 on buys nothing that day, as before; `close` can take longer, because it waits until every open buy has ended, and shares of such a buy that have arrived are sold only then (their stop works meanwhile). While Robinhood refuses account readings, a position missing from the last one waits, its sale and stop too; and if a day-4 position is missing when room is needed (L5), the next one can be sold instead.
- Corrections to the entry handoff-split below: not every other text file has the limit of 10,000 bytes, RULES.md and log-analyst.md have higher ones. CLAUDE.md now says that weaker results are "logged as a record"; that follows from the split of HANDOFF.md. Open item 8 in HANDOFF.md now says that X3 is looked at again after "10 NEW rallies" (before: "10 or more noted"); the older text already meant new ones.

## Build tools (2026-12-23, after r164, no version change: no trading code changed): handoff-split
HANDOFF.md and CHANGELOG.md are short now (user): at most 10,000 bytes each, like every other text file; `tools/records.py` no longer has them on its list of exceptions. HANDOFF.md holds what a new session needs first; its old text, word for word, is in the records. The open items keep their numbers. The eight rules that count but are missing in RULES.md are named in HANDOFF.md until they are added there. CLAUDE.md: what a new session reads first, and that the number of slots is chosen again each time a strategy is added (user). README.md and `builder.md` no longer point to parts of HANDOFF.md that moved. RULES.md is unchanged.

## Build tools (2026-12-23, after r164, no version change: no trading code changed)
`tools/records.py`, new (user): the old text of HANDOFF.md, CHANGELOG.md and PLAN.md will move, word for word, into small files ("records") outside the repository. The tool finds, shows, adds and checks them; `check` finds lost lines, changed records, broken links, missing index lines, account numbers and keys, and text files over 10,000 bytes. Files that are not split yet may not grow; PLAN.md only gives a note until all its old lines are cut. `tools/gate.py` runs this check and the 16 replays on the new code, and fails if one is bad. `tools/release.py dev` runs the check for every build, also text-only; for a rollback it only prints the faults. `tools/keep.py backup` copies the records too, and none of them if the records folder has a fault, so that a good copy is never overwritten by a damaged one.

## Build tools (2026-12-23, after r163, no version change: no trading code changed)
`auditor.md` (user): limit 250k tokens instead of 80k, which was too little for r164. Fixed order of work: order code, exits and state file, new tests, texts. "Not finished" stays a FAIL, now with a list of what was not read.

## r163 (2026-12-23)
P14 (user). B5, new: deposits and withdrawals. Before, a deposit raised the peak like a gain and could hide a loss from the breakers, a withdrawal looked like a loss, and `report` counted a deposit as profit. Now each guard check compares the change in cash with the shares bought and sold (`trader/money.py`). Money that no trade explains does not raise the peak; from 1% of the account the status asks what it was. `python -m trader money deposit | withdrawal | neither` answers: the peak and the day's start shift by the amount (not one that already contains it), the order ceilings are recalculated, and `report` adds it to the starting amount. An answer never ends a breaker stop. `money record` counts an old deposit in `report` only. An error in this code never stops exits or the guard; the peak is then not raised. RULES.md: row B5, P14 closed, P23 new (a large purchase by hand looks like a loss; not fixed here). The log-analyst checks deposits before sizes and breakers.

## Build tools (2026-12-23, no version change: no trading code changed)
`tools/audit.py`, new: the only way to start an audit. It runs the auditor as a separate session on the user's Pro login, without the API key, and refuses any other login; the session can write only its own audit file. `tools/keep.py`, new: the cost file and the backup of PLAN.md to OneDrive. `tools/gate.py`: runs the check that the real records are untouched too (707 checks, as in the suite), better advice when dev moved on, a wrong name under `replaces` fails, `task.md` counts for a build without cases. `tools/release.py`: says ROLLBACK only when the version number goes down, names an audit file with an unclear first line. The build routine in CLAUDE.md no longer has commits, tags or pushes by hand; a deny rule blocks the release to main for Claude. RULES.md, text only: S4 and X9 say what the user decided, P19 to P22 are new open problems for the build of P17 and P18.

## Build tools (2026-12-22, no version change: no trading code changed)
New helper agents `builder` and `auditor`; the tester works from a case file. `tools/gate.py` runs each new test on the old and the new code. `tools/release.py` commits, merges and pushes a build only with a gate PASS and an audit PASS for exactly that diff; main and the live folder only after the user's typed yes. It never starts, stops or restarts the trader. A rollback is now a release of an earlier version (CLAUDE.md).
