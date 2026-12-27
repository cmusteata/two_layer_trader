# Instructions for Claude Code in this repository

This is a LIVE trading system (Robinhood agentic account, real money). The lead reads HANDOFF.md first in a new session, all of it, then
`../PLAN.md` if it plans or leads work. RULES.md: only the rows it needs. Older texts are records: `tools/records.py find`, never read whole.

## Working agreement
- (User, 2026-12-22) Keep replies short.
- (User, 2026-12-22) Bug fixes that restore a written rule may ship.
  Any change to a rule waits for me.
- (User, 2026-11-12, replaces "trade every session") Live money only on setups that are positive after costs
  on history: hindsight-free stock lists, counted per day, both halves of the period (data/research/).
  Regular hours only; nothing is bought in premarket, after hours or overnight. Base changes on data (bar replays, live fills), not on one session.
- (User, 2026-12-22; first written by Claude, 2026-11-16) A live rule changes only if the new rule beats the current one
  in a paired test on the same days with t >= 2 (and both halves agree), unless I decide otherwise; then mark the rule
  unproven in RULES.md. Weaker results are logged as a record (evidence, "unproven") and re-tested when more data exists. A live
  day can suggest a test, never decide it.
- (User, 2026-12-22) Batch small related fixes into one build, not unrelated ones.
- (User, 2026-12-22) Self-tests must never call live services (Robinhood, Yahoo): inject fakes (e.g. `overnight_reader`,
  loaders).
- (User, 2026-12-22) Never place, cancel, or modify orders, and never call Robinhood write tools yourself.
- (User, 2026-12-21) Never start, stop, restart, pause, resume or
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
- (User, 2026-12-23) Every audit of a build runs as a separate session that can't see the chat. Only `tools/audit.py` starts it, never the
  Agent tool, and no agent starts `claude -p` in any other way. The script removes ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN first and
  refuses if the session is not on my Pro login.
- (User, 2026-12-23) Never run `tools/release.py main` yourself: only I do, in a terminal window. Enforced by deny rules.
- (User, 2026-12-10) Any new setup or pick list that holds overnight takes only stocks that
  Robinhood trades 24 hours. For the sell-off this is RULES.md E3.
- (User, 2026-11-16) The number of slots (RULES.md S1) is chosen again each time a strategy is added.

- (User, 2026-12-22) RULES.md is the reference for every live rule. A build that changes a live rule updates RULES.md in
  the same commit. No test's expected value is changed without naming the rule (RULES.md ID) that justifies it. RULES.md
  is public: no account numbers, balances or trade amounts.
- (User, 2026-12-22) Rules audit: the reconciler recalculates each day with a signal or an order from RULES.md. For each confirmed
  contradiction report: the root cause and why tests and audit missed it; the fix (live code differs from the tested rule:
  fix the code; the rule itself should change: propose it and wait for the user); a test from the tester whose expected
  value comes from RULES.md, never from the code's output; one process improvement for the whole kind of mistake
  (propose it, the user decides).
- The lead passes the user's orders on word for word and talks to the keeper, analyst, auditor, quant and reconciler, never to the tester or
  the builder. It writes no rules, cases, tests or code. It runs the scripts. Until a script does it, the lead starts the tester and the
  builder, only with the analyst's text.
- One build changes one rule. After each step the lead shows the result and waits for the user. The first REJECT of the instructions goes back to the analyst. Any other REJECT, a FAIL or a BREACH stops everything.
  One audit per build. After a FAIL the user decides, and nobody suggests another round.
- Every agent of the chain works in its own folder without a command line. Keeper: task, rules, log. Analyst: task, the approved rule and
  the rules it works with. Tester: instructions, rules, existing tests. Builder: instructions, rules, existing code.
- An agent raises a problem: the lead first writes down its own opinion, then asks the first two of keeper, reconciler, quant, analyst who
  neither raised it nor wrote the work. Both get only the problem and its proof, word for word. They answer ACCEPT (it stays) or REJECT,
  with proof. No proof, no vote: ask the next one. If the lead raises it, or at the second REJECT of the instructions, three agents vote.
  Two ACCEPT: the lead closes it and gives the user one line. Two REJECT or too few votes: the user gets one page with who raised it, the
  proof and the decision to make. Both show every vote, also those that did not count and why. A FAIL or BREACH stands and always goes to
  the user, the vote is only on the cause. A vote never replaces a missing AGREE or acceptance: that goes to the user.
- Always to the user: the list of cases before work starts, a changed rule, the release to live.
- A rule changes only when the user, the lead and the keeper have all said AGREE. A closed challenge stays closed without new proof.
- The type of a case, bug or guard, is read from the test run on the old code. The lead enters it and shows it to the user. A case for a changed sentence that comes out as guard needs the user's yes.
- The auditor's reports go only to the lead, never to the tester or the builder.
- The lead recalculates the main numbers of the quant.
- Using another agent's work, or a statement that the log or the files disprove, is a BREACH.
- Work starts only when the tester and the builder have both accepted the same instructions. If one word changes, both must accept again.
- After each job the lead checks the log. Anything outside these rules is a BREACH: the work is not used, whatever its result.
- There are no exceptions to these rules, for no agent and no result. Only the user can change them.
- If decisions disagree: first the user's decision about that rule, then the rule's text, then 'what never happened is no fault'. The user's
  decisions are always in cases.json, or in task.md for a build without cases.

## Build routine (every change; User, 2026-12-22, changed 2026-12-23)
Work in the clone, on a branch `build/<name>` from dev. Nobody commits, merges, tags or pushes by hand: `tools/release.py` does that. The
scripts run with `../../two_layer_trader/.venv/Scripts/python.exe`.
The lead makes the folders for the agents, copies the tester's checks.json unchanged and the names of the removed checks into the field replaces in cases.json, and puts the list of files the tester and the builder opened into the report folder for the auditor, copies their finished work into the clone unchanged, saves their answers, and writes CHANGELOG.md, HANDOFF.md and message.txt. The keeper writes the row in RULES.md.
1. Trading code: the cases (`../reports/<name>/cases.json`), the tester turns them into self-tests in trader/selftest.py. No
   trading code: `task.md` in that folder says what was asked.
4. Add a short entry at the top of CHANGELOG.md (version, date, what changed and why).
5. Update HANDOFF.md (and CLAUDE.md when the working agreement or routine changes) so they describe the
   system as it now is. Rewrite
   "Current state" (latest numbers from `python -m trader` / `why`), "Open items" (remove closed
   ones, the others keep their numbers) and any rule text your change makes outdated. It and CHANGELOG.md stay under 10,000 bytes: what goes out gets a record first.
6. Commit message (`rNN: <summary>`) in `../reports/<name>/message.txt`, `git add -A`, then `tools/gate.py`: the full suite on the old
   and the new code. It must say PASS.
7. `tools/audit.py`. It must say PASS too.
8. Show the user the result and the diff of every protected file, with the command to approve it. After the user's yes:
   `tools/release.py dev` commits, merges into dev and pushes.
9. Only the user releases, in a terminal window in the clone's folder, with the same
   script and `main`: tag, GitHub and the live folder. Then the user restarts with `! python -m trader restart`; confirm with
   `python -m trader` that the new version is RUNNING.

## Rollback
(User, 2026-12-22) No agent rolls back the live folder. A rollback is a release of an earlier version by `tools/release.py`,
only after the user's yes, and the user restarts:
1. In the clone, on a branch `build/rollback-rNN` from dev: `git restore --source=rNN --staged --worktree trader RULES.md`, and a
   line in CHANGELOG.md and HANDOFF.md. The commit message goes into `../reports/rollback-rNN/message.txt`. `git add -A`, no
   commit. The user approves RULES.md if it changed.
2. `../../two_layer_trader/.venv/Scripts/python.exe tools/release.py dev`. The self-tests must pass. rNN
   was released before, so gate and audit are needed only if the script says so: when other files than trader/, RULES.md and text change.
3. The user runs the same with `main` in a terminal window, in the clone's folder, types the yes, and restarts the trader.
