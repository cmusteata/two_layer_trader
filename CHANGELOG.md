# Changelog

Older entries (r165 and before, r168) are private records, one per build, word for word: `python tools/records.py show chg-r104`. An entry leaves this file only when it has its record.

## Agents (2026-12-27): log-analyst removed
`reconciler` does its work (user). `records.py` loses the limit for its file.

## r173 (2026-12-26): one rule for orders, one for shares
The user's decision (rules O6 and X10, his words). O7, O8 and B4 are gone. r172 was never released.
- **No answer to an order (O6):** the trader buys nothing, no stock at all, until Robinhood's list says open, filled, ended, or doesn't show the order 20 seconds after the error. Before: the other picks after 90 seconds. S6 loses its 30 seconds for a sale without an answer.
- **Never a second order in a stock:** a stop waits until a buy still open in that stock is cancelled or filled. It can come later than before.
- Gone: the trader's own order number (`ref_id`), telling the user's orders from the trader's, following orders that turn up late, the repair of a split from before r144.
- **Robinhood's shares and average cost count (X10):** a new cost is taken over also when the number of shares is the same. Splits of any size are recognized. Reasons: own order, split with its ratio, or "changed by Robinhood".
- `gate.py`: the two replays without any answer to the second buy expect 1 position, not 4.
- After a sale without an answer the position ends only after 3 account readings in a row without the shares (X12). Before: after one.

## r171 (2026-12-26): signals, weights, lessons and statistics removed
The user wants smaller code. No rule and no trade of a setup changes.
- Gone: `learnshadow.py`, `backtest.py`, the commands `show`, `bars`, `tools`, the daily list of candidates and its refresh every 30 minutes, price bars for shares bought by hand, and in `_sell` the wait for a tighter spread, which no sale used any more.
- A sale no longer writes the weights file. New trade records and `TRADE closed` events have no signals or lessons. Old files stay as they are.
- `status` has no Universe, Size, Shadow, Learning and no stop per position (it was never the stop that sells); the start screen has no "Learning mode" line.
- Old settings are ignored: `robinhood_lists`, `learn_max_stocks`, `exit_mode`; `entry_mode: playbook` still means no buys.
- To log in without starting the trader there is no command any more (it was `tools` or `bars`).

## r170 (2026-12-26): the old momentum entries removed
The user wants smaller code. The setups are the only mode now; no rule changes, and no trade of a setup.
- Gone: `playbook.py`, `macro.py`, `overnight.py`, `riskview.py`, the momentum buys, exits and guards in `learnmode.py`, the commands `macro` and `mag7`, and their lines in `status`. No more `learn_equity` events: `show` has no day total for new days.
- Bug fix (X9): for shares bought by hand the trader could replace the average cost with the price of the last buy (`_rebuild`), so the 20% stop counted from the wrong price. New positions count from the average cost, as the rule says. One saved earlier with a replaced price isn't corrected until its number of shares changes; none is open.
- A position of a kind that no setup knows gets the 20% stop of shares bought by hand and, as before, is sold before a weekend or holiday (shares bought by hand are kept); there is none.

## Build tools (2026-12-26, after r169): checkguard
`gate.py` refuses a removed or changed old check without a reason in the report folder's `checks.json` (user; it happened twice in r169).

## r169 (2026-12-26): the old strategy engine and the Claude calls removed
The user wants smaller code. No rule and no trade changes; `start` opens the same live trader in all four sessions.
- Gone: 13 files (`executor.py`, `evolve.py`, `analyst.py`, `usage.py` and the rest of that engine), most of `backtest.py`, their settings, ten commands (`symbol`, `scan`, `setup`, `analyze`, `lessons`, `review`, `backtest`, `tune`, `evolve`, `quote`) and the options of that engine.
- `report` and the status show no Claude costs; `bars` reads SPY. Keys in config.yaml that nothing uses do no harm.

## Build tools (2026-12-25, after r166, no version change: no trading code changed): loop
From the user's order for builds that need fewer steps by hand.
- Drafts: CLAUDE.md, RULES.md and `.claude/agents/*.md` change as whole files in `../reports/<build>/draft/`. `gate.py`, `audit.py` and `release.py` test, audit and release the staged tree with the drafts laid over it, and the id covers them. The repo's own files stay as approved until the user's yes. The auditor always works by the instructions in dev.
- `audit.py`: after a gate FAIL a short check of the failed tests only (`check.md`), never a PASS. `NOT FINISHED` is its own result: no PASS, but it doesn't block a later one.
- `gate.py suite`: only the suite, in any copy, on the files as they are on disk, with the example settings.
- `release.py main` also runs on a build branch: it checks everything, shows the changed sentences of the drafts, old next to new, and asks for one yes. Then it approves these texts in the lock, releases to dev, main and the live folder, and restarts the trader if `trader/` changed, on dev and after a rollback too. Before the yes it says whether the trader is running; a restart also starts a stopped one. After a failure: no restart, and what is done, what isn't and how to go on. The block from 15:15 to 16:00 stays. `release.py dev` refuses a build with drafts.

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

## Build tools (2026-12-23, after r164, no version change: no trading code changed): handoff-split
HANDOFF.md and CHANGELOG.md are short now (user): at most 10,000 bytes each, like every other text file; `tools/records.py` no longer has them on its list of exceptions. HANDOFF.md holds what a new session needs first; its old text, word for word, is in the records. The open items keep their numbers. The eight rules that count but are missing in RULES.md are named in HANDOFF.md until they are added there. CLAUDE.md: what a new session reads first, and that the number of slots is chosen again each time a strategy is added (user). README.md and `builder.md` no longer point to parts of HANDOFF.md that moved. RULES.md is unchanged.

## Build tools (2026-12-23, after r164, no version change: no trading code changed)
`tools/records.py`, new (user): the old text of HANDOFF.md, CHANGELOG.md and PLAN.md will move, word for word, into small files ("records") outside the repository. The tool finds, shows, adds and checks them; `check` finds lost lines, changed records, broken links, missing index lines, account numbers and keys, and text files over 10,000 bytes. Files that are not split yet may not grow; PLAN.md only gives a note until all its old lines are cut. `tools/gate.py` runs this check and the 16 replays on the new code, and fails if one is bad. `tools/release.py dev` runs the check for every build, also text-only; for a rollback it only prints the faults. `tools/keep.py backup` copies the records too, and none of them if the records folder has a fault, so that a good copy is never overwritten by a damaged one.