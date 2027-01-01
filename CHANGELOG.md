# Changelog

Older entries (r166 and before, r168; r169 and loop: `chg-074`; r170, r171 and checkguard: `chg-078`; the agents: `chg-072`, `chg-073`, `chg-076`; folders to handoff-short: `chg-084`; r173: `chg-086`; agents-dry-run: `chg-087`) are private records, one per build, word for word: `python tools/records.py show chg-r104`. An entry leaves this file only when it has its record.

## Build tools (2027-01-01): lock-gate
The user's order, written by the lead. No rule changes, the locks stay as they are.
- `tools/lock_tests.py`: fixed tests of `lead_check.py`, `folder.py`, `lock.py` and `release.py`, in every gate.
- `tools/lock_stories.py`: made-up stories against `lead_check.py` that look at the damage; 5,000 at the gate when a lock file differs from dev.
- `gate.json` has the seconds of each part.

## Build tools (2027-01): lead
The user's order, written by the lead. No rule changes, nothing in `trader/`.
- `.claude/agents/lead.md` and `.claude/lead_check.py`, new: the lead's commands; what isn't listed is blocked. Only the copies in `../lock` count.
- `tools/log-check.py`, new: tokens, calls, questions.
- BUILD.md (`lead-texts`): the lead goes on by itself, no stop after each step.

## Build tools (2027-01-01): own-restart
The user's decision: only the user restarts the trader. No rule changes, nothing in `trader/`.
- `release.py main` ends when the new files are in the live folder. If `trader/` changed, it shows the command to restart; until then the running trader has the old version. CLAUDE.md, BUILD.md and ROLLBACK.md say the same.

## r177 (2026-12-31): the command `shadowhold` is back
The user's decision. No rule changes, no trade changes: it is a research record and never sends an order.
- `trader/shadowhold.py` and its command (`--verbose`: each stock) are back as they were before r168. `close` saves a copy of each setup position again, before the sale; an error there never holds up the sale.
- New: a sale recorded as "changed by Robinhood ..." is followed as if kept, like "sold by hand" before.
- New: a share the user bought himself counts like a bought pick. If SPY's level at its buy is missing, SPY's close on that day stands in.
- Fixed: the day of a sale by `close` is taken from the journal (UTC) in New York time, so the real sale price is found also for a sale from 20:00 (19:00 in winter).
- Its 24 old checks are back. Known gaps: P48 in PROBLEMS.md.

## r176 (2026-12-31): no ceilings, no sale to make room (L4, L5 gone)
The user's decision. L4 never blocked a buy but could wrongly block one later; L5 never fired.
- When cash is short only S3 counts: the whole shares it covers, else the pick is skipped. Nothing is sold for a pick.
- S7, O2, B5 and B6 lose the words about both. P33 and P43 are closed (`chg-085`).
- Gone with them: the 30 minutes without buying back a stock sold for room. The old settings in `config.yaml` change nothing; `scale_limits` and `MANAGEMENT_DEFAULTS` stay for the stories and replays.

## Texts (2026-12-30): auditor
Texts only (user), written by the lead: no rule changes, nothing in `trader/`.
- `auditor.md` has the same form as the other five agent files: who the agent is, the same rules word for word, what it gets, what it checks, its answer, what it never does. What it checks and its order of work stay word for word, with two small additions: point 8 also names files from `data/`, and in a study results are counted per day.
- It gets the report folder and the clone, nothing else. New on its list: `differences.json` and `not_needed.json`. What counts if decisions disagree stands there too, word for word from CLAUDE.md.
- `auditor/RULES.md`: the source of its list is also the record `chg-083`.

## Texts (2026-12-30): paths
Texts and settings only (user), written by the lead: no rule changes, nothing in `trader/`.
- No absolute path is left in the repo's settings and agent files: the hooks find Python from the project folder. The quant's Python command is in its `task.md`, BUILD.md says that it gets it. README.md has a list for moving the robin folder.
- `.claude/settings.json`: the 11 rules with `~/robin/` now count on the whole PC (`//**/`). Messages from other sessions are refused (`crossSessionInbound`).
- The five agent files begin with who the agent is, then the same rules word for word, then what it gets, does and delivers, and what it never does. `analyst`, `tester` and `builder` have new descriptions and no token limit.
- SETUP_GIT.md (`chg-082`) and the closed problems of PROBLEMS.md (`chg-083`) are records.
- `tester/RULES.md`: the tests of C28 and C29 from r174 in the rows of B1, B2, B5 and X10.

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
