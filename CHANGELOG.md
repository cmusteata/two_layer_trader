# Changelog

Older entries (r166 and before, r168; r169 and loop: `chg-074`; r170, r171 and checkguard: `chg-078`; the agents: `chg-072`, `chg-073`, `chg-076`) are private records, one per build, word for word: `python tools/records.py show chg-r104`. An entry leaves this file only when it has its record.

## r175 (2026-12-30): learnmode.py is engine.py, LearnTrader is Engine
Only names (user): no rule changes, and the trader does nothing differently. Names of saved files stay.
- `stories_world.py` knows both names, so older versions can still play the stories.
- The test functions `learnmode_tests` and `_learnmode_tests` keep their names: `engine_tests` already exists.
- `.claude/BUILD.md`: a shorter way for a build that changes only names.

## r174 (2026-12-30): every share in the account belongs to the trader
The user's decision: nobody trades by hand in this account, so the trader no longer treats any share differently.
- **X9, new:** 1 share or more of a stock no setup holds becomes a sell-off position, bought that day, with all its exits. Before: "manual", sold only at -20%.
- **S5 is gone:** every share counts in the account, in the size of a pick (S1) and in the breakers (B1, B2). P23 is closed. S6, X8, H2 and O9 lose the words about manual shares.
- **Lost records (O9):** the shares are sell-off positions and the user is told that their days count from today.
- Limit on the size of a pick (S4): shares taken over don't start it, a rejected first buy leaves none, a handover starts it, and it ends when the last sell-off position is sold.
- No average cost, or $0: no stop and no sale for room until Robinhood gives one; sold by day or rally; its profit is recorded as 0. Without a price too, the account value is unknown: no buys.
- The stop of a sell-off position (X4) is exact at 20%. SPY's level for shares taken over is the close of their first day; none: sold on day 5.
- The breaker check runs after the prices are read, not before. Shares moved in without cash can lead to the question "deposit?" (B5).
- `_sync_manual` is now `_sync_position`. `stories_world.py` shows the real kind of a position.

## Texts (2026-12-29): auditor-text
Text only (user), written by the lead: no rule changes.
- `auditor.md`: the gate measures the type of a case; the auditor reads each changed helper of the tests and says whether a test checks less than before; `opened-files.md` is on its list.
- `.claude/BUILD.md`: the lead writes tests or code only if the user orders it for a build of texts and scripts, never `trader/` or a rule. It writes the rows of analyst, quant, reconciler and auditor word for word from what they answer.

## Build tools (2026-12-29): way
Asked by the user, written by the lead on the user's order, no tester and no builder. No rule changes, nothing in `trader/`.
- `.claude/BUILD.md`, new, protected by the lock: the way of a rule change in 12 steps, the shorter ways, how a rule is worded, the votes, the agents' folders. CLAUDE.md and HANDOFF.md only point there. Texts and scripts now go through to the end and stop once, before the release (user).
- `tools/cases.py`, new: `hide` gives tester and builder the instructions without the solution, `compare` lays the results of analyst, tester and builder side by side. Each case has a `result`, a list of plain facts; `analyst.md`, `tester.md` and `builder.md` say what they are.
- `analyst.md`: checks the sentence of a rule before it writes cases; NO PROOF in a vote. `tester.md`: the form of `checks.json`, the worked example of a new rule.
- The agent `keeper` is gone (user): the lead words a rule together with the user, the analyst checks the sentence. `reconciler`, `quant` and `analyst` vote. `folder.py` knows five agents.
- `gate.py`: its replays are in `tools/replays/`, no longer in `../d2`. Their prices stay out of git; if they are missing, the gate says so and where the copy is. The share counts in `replay.py` are made up. `stories.py`: a worker that dies while starting no longer hangs the run.
- `.claude/settings.json`: no git status and commit titles for the agents, and for no session here (`includeGitInstructions`).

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

## r173 (2026-12-26): one rule for orders, one for shares
The user's decision (rules O6 and X10, his words). O7, O8 and B4 are gone. r172 was never released.
- **No answer to an order (O6):** the trader buys nothing, no stock at all, until Robinhood's list says open, filled, ended, or doesn't show the order 20 seconds after the error. Before: the other picks after 90 seconds. S6 loses its 30 seconds for a sale without an answer.
- **Never a second order in a stock:** a stop waits until a buy still open in that stock is cancelled or filled. It can come later than before.
- Gone: the trader's own order number (`ref_id`), telling the user's orders from the trader's, following orders that turn up late, the repair of a split from before r144.
- **Robinhood's shares and average cost count (X10):** a new cost is taken over also when the number of shares is the same. Splits of any size are recognized. Reasons: own order, split with its ratio, or "changed by Robinhood".
- `gate.py`: the two replays without any answer to the second buy expect 1 position, not 4.
- After a sale without an answer the position ends only after 3 account readings in a row without the shares (X12). Before: after one.
