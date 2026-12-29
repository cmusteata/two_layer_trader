# Changelog

Older entries (r166 and before, r168; the agents: `chg-072`, `chg-073`) are private records, one per build, word for word: `python tools/records.py show chg-r104`. An entry leaves this file only when it has its record.

## Build tools (2026-12-29): gate2
Asked by the user, written by the lead on the user's order, no tester and no builder. No rule changes, nothing in `trader/`.
- `gate.py`: the type of a case is measured (bug or guard), no longer written. New run: old tests on the new code; an old test may only go if it is named and fails there or isn't reached; if only its new form passes, `checks.json` needs a reason. `run_all` needs no reason for calls of new tests. If `trader/` changes, `compare.py` plays 300, then 5,000 stories: without a rule change or a bug any difference is a problem, else each group needs the user's yes in `differences.json`. First of all the report folder must be complete.
- `compare.py`: compares the average cost at the end; a dead worker is a story that breaks off; `--name` is a must, a folder with other results is refused; the saved stories are in `../reports/stories-saved/`.
- `release.py main`: says "Trading changes" or "Trading stays"; the answer is `yes rNN` or `yes`; two typos are allowed.

## Build tools (2026-12-29): compare
Asked by the user, written by the lead on the user's order, no tester and no builder. No rule changes, nothing in `trader/`, not in the gate.
- `tools/compare.py`, new: two versions of the trader play the same made-up stories; what differs is grouped, without a verdict.
- `tools/stories.py`, `tools/stories_world.py`: story maker and pretend Robinhood of 2026-12-24, without the judge. About every third story has values close to a limit of the rules.

## Texts (2026-12-28): agents-dry-run
Text only (user), from the dry run dry-S4: no rule changes. The tester, no longer the analyst, names the existing tests that contradict a case or the rule; they go or change only after the user's yes. A worked example changes only if its numbers are no longer right. SKIPPED also raises the version. The analyst's file is instructions.json. Reconciler and quant can vote. CLAUDE.md: what is in an agent's folder.

## Build tools (2026-12-28): folders
Asked by the user, so that the six agents give independent opinions. No rule changes, nothing in `trader/`.
- `tools/folder.py`, new: before every tool of keeper, analyst, tester, builder, quant and reconciler it blocks everything outside `../reports/<job>/<agent>/`. The quant may run its own scripts there, one plain command. Their own files start it; an error, a missing script or more than 10 seconds blocks too. What it allows it also approves, so the user is not asked; the deny and ask rules still count.
- `.claude/settings.json`: a message that starts or continues one of the six is only the path of its folder, or "task.md has changed, read it again.", and only in the mode default or accept edits: in auto mode Claude Code copies the user's messages to the agents. CLAUDE.md: everything an agent needs to know is in its task.md.

## Texts (2026-12-28): leftovers
Text only (user): no rule changes. CLAUDE.md: build routine numbered 1 to 7; 'what never happened is no fault' counts only for trading events. Small corrections in HANDOFF.md, ROLLBACK.md and `quant/RULES.md` (H1).

## Texts (2026-12-28): problems
Restructure only (user): no rule changes. `lead/RULES.md` is now PROBLEMS.md, the rollback steps of CLAUDE.md are in ROLLBACK.md. New: from r174 on a rollback also takes the agents' files, `*/RULES.md`, from the same version. The texts now say that `release.py main` restarts the trader itself.

## Build tools (2026-12-28): audit-max
`audit.py` accepts a claude.ai login with the plan Pro or Max, nothing else (user: upgraded to Max). Before: only Pro, so it would refuse every audit. CLAUDE.md says the same. No rule changes.

## Texts (2026-12-28): omit-claude-md and handoff-short
Text only (user): no rule changes.
- omit-claude-md (1020a90): six agent files no longer load CLAUDE.md.
- handoff-short: "For the next builder" and "Robinhood traps" moved from HANDOFF.md to `builder/RULES.md`, two points of CLAUDE.md to `quant/` (E3) and `lead/` (S1). The point about self-tests left CLAUDE.md, `tester.md` has it. A text-only build has no drafts.

## Agents (2026-12-28): RULES.md short
Text only (user): no rule and no status changes. RULES.md keeps ID, Rule and Status. Since and Check are in `reconciler/RULES.md`, Research in `quant/`, Code in `builder/`, Test in `tester/`, "Open problems" in `lead/`: these are the originals now. The auditor's list of rules without a passing test is short.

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
