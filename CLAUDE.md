# Instructions for Claude Code in this repository

This is a LIVE trading system (Robinhood agentic account, real money). Read HANDOFF.md first.

## Working agreement
- (User, 2026-12-22) Keep replies short.
- (User, 2026-12-22, replaces the standing instruction of 2026-11-10) Bug fixes that restore a written rule may ship.
  Any change to a rule waits for me.
- (User, 2026-11-12, replaces "trade every session") Live money only on setups that are positive after costs
  on history: hindsight-free stock lists, counted per day, both halves of the period (data/research/).
  Regular hours only; nothing is bought in premarket, after hours or overnight. (User, 2026-11-17) Momentum shadow
  research is removed (r116). Base changes on data (bar replays, live fills), not on one session.
- (User, 2026-12-22; first written by Claude, 2026-11-16) A live rule changes only if the new rule beats the current one
  in a paired test on the same days with t >= 2 (and both halves agree), unless I decide otherwise; then mark the rule
  unproven in RULES.md. Weaker results are logged in HANDOFF.md as "unproven" and re-tested when more data exists. A live
  day can suggest a test, never decide it.
- (User, 2026-12-22) Batch small related fixes into one build, not unrelated ones.
- (User, 2026-12-22) Self-tests must never call live services (Robinhood, Yahoo): inject fakes (e.g. `overnight_reader`,
  loaders).
- (User, 2026-12-22) Never place, cancel, or modify orders, and never call Robinhood write tools yourself.
- (User, 2026-12-21, replaces the 2026-11-11 restart permission) Never start, stop, restart, pause, resume or
  close the trader yourself, and never create, edit or delete its control files (STOP, PAUSED, CLOSE_ALL), even
  when the user asks. Tell the user to run it: `! python -m trader restart` (or start / stop / pause / resume /
  close). Then confirm with `python -m trader` that the new version is RUNNING. Enforced by deny rules in
  .claude/settings.json (also: no reading config.yaml or .robinhood_*.json, by any tool or shell command).
- (User, 2026-12-22) Never commit secrets or records: .robinhood_*.json, config.yaml, data/ (see .gitignore).
- (User, 2026-12-21) If a permission rule blocks a command, stop and tell me which command was blocked and why.
  Never reword, split or restructure a command to get past a deny rule, even if the intent is harmless. I decide
  whether to adjust the rule.
- (User, 2026-12-22) No trading rule or permission is kept only in Claude's memory notes. If it matters, it goes into
  CLAUDE.md or RULES.md with my approval.
- (User, 2026-12-10; until now only in a memory note) Any new setup or pick list that holds overnight takes only stocks that
  Robinhood trades 24 hours. For the sell-off this is RULES.md E3.

- (User, 2026-12-22) RULES.md is the reference for every live rule. A build that changes a live rule updates RULES.md in
  the same commit. No test's expected value is changed without naming the rule (RULES.md ID) that justifies it. RULES.md
  is public: no account numbers, balances or trade amounts.
- (User, 2026-12-22) Rules audit: the log-analyst recalculates each trading day from RULES.md. For each confirmed
  contradiction report: the root cause and why tests and audit missed it; the fix (live code differs from the tested rule:
  fix the code; the rule itself should change: propose it and wait for the user); a test from the tester whose expected
  value comes from RULES.md, never from the code's output; one process improvement for the whole kind of mistake
  (propose it, the user decides).

## Build routine (every change; User, 2026-12-22)
1. Make the change; add or update self-tests in trader/selftest.py for it. Live rule changed: update its RULES.md row too.
2. Run the related tests while working, then the full suite once:
   `python -m trader test --price 25` - all checks must pass.
3. Bump `__version__` in trader/__init__.py (format `YYYY.MM.DD-rNN`, NN = previous + 1).
4. Add a short entry at the top of CHANGELOG.md (version, date, what changed and why).
5. Update HANDOFF.md (and CLAUDE.md when the working agreement or routine changes) so they describe the
   system as it now is. Do not only append lines: rewrite
   "Current state" (latest numbers from `python -m trader` / `why`), "Open items" (numbered in
   order, remove closed ones) and any rule text your change makes outdated. Keep it concise;
   it is used to start new conversations.
6. Commit with message `rNN: <summary>` and tag `rNN`; push both (`git push` then `git push origin rNN`;
   `--follow-tags` skips our lightweight tags).
7. Tell the user: what changed, test result, and to restart it themselves with `! python -m trader restart`;
   then confirm with `python -m trader` that the new version is RUNNING.

## Rollback
(User, 2026-12-22) No agent rolls back the live folder. A rollback is a release of an earlier version by `tools/release.py`,
only after the user's yes, and the user restarts:
1. In the clone, on a branch `build/rollback-rNN` from dev: `git restore --source=rNN --staged --worktree trader RULES.md`, and a
   line in CHANGELOG.md and HANDOFF.md. The commit message goes into `../reports/rollback-rNN/message.txt`. `git add -A`, no
   commit. The user approves RULES.md if it changed.
2. `../../two_layer_trader/.venv/Scripts/python.exe tools/release.py dev`. It needs no new audit,
   because rNN was released before; the self-tests must pass.
3. The user runs the same with `main` in a terminal window, in the clone's folder, types the yes, and restarts the trader.
