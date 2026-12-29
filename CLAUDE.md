# Instructions for Claude Code in this repository

This is a LIVE trading system (Robinhood agentic account, real money). The lead reads HANDOFF.md first in a new session, all of it, then
`../PLAN.md` if it plans or leads work, and .claude/BUILD.md before any build and before it starts an agent. RULES.md: only the rows it needs. Older texts are records: `tools/records.py find`, never read whole.

## Working agreement
Everything in this file and in .claude/BUILD.md is the user's decision.
- Keep replies short.
- Bug fixes that restore a written rule may ship.
  Any change to a rule waits for me.
- Live money only on setups that are positive after costs
  on history: hindsight-free stock lists, counted per day, both halves of the period (data/research/).
  Regular hours only; nothing is bought in premarket, after hours or overnight. Base changes on data (bar replays, live fills), not on one session.
- A live rule changes only if the new rule beats the current one
  in a paired test on the same days with t >= 2 (and both halves agree), unless I decide otherwise; then mark the rule
  unproven in RULES.md. Weaker results are logged as a record (evidence, "unproven") and re-tested when more data exists. A live
  day can suggest a test, never decide it.
- Never place, cancel, or modify orders, and never call Robinhood write tools yourself.
- Never start, stop, restart, pause, resume or
  close the trader yourself, and never create, edit or delete its control files (STOP, PAUSED, CLOSE_ALL), even
  when the user asks. Tell the user to run it: `! python -m trader restart` (or start / stop / pause / resume /
  close). Then confirm with `python -m trader` that the new version is RUNNING. Enforced by deny rules in
  .claude/settings.json (also: no reading config.yaml or .robinhood_*.json, by any tool or shell command).
- Never commit secrets or records: .robinhood_*.json, config.yaml, data/ (see .gitignore).
- If a permission rule blocks a command, stop and tell me which command was blocked and why.
  Never reword, split or restructure a command to get past a deny rule, even if the intent is harmless. I decide
  whether to adjust the rule.
- No trading rule or permission is kept only in Claude's memory notes. If it matters, it goes into
  CLAUDE.md or RULES.md with my approval.
- Every audit of a build runs as a separate session that can't see the chat. Only `tools/audit.py` starts it, never the
  Agent tool, and no agent starts `claude -p` in any other way. The script removes ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN first and
  refuses if the session is not on my Pro or Max login.
- Never run `tools/release.py main` yourself: only I do, in a terminal window. Enforced by deny rules.

- RULES.md is the reference for every live rule. A build that changes a live rule updates RULES.md in
  the same commit. No test's expected value is changed without naming the rule (RULES.md ID) that justifies it. RULES.md
  is public: no account numbers, balances or trade amounts.
- Rules audit: the reconciler recalculates each day with a signal or an order from RULES.md. For each confirmed
  contradiction report: the root cause and why tests and audit missed it; the fix (live code differs from the tested rule:
  fix the code; the rule itself should change: propose it and wait for the user); a test from the tester whose expected
  value comes from RULES.md, never from the code's output; one process improvement for the whole kind of mistake
  (propose it, the user decides).
- Every change goes the way in .claude/BUILD.md: the steps, the agents and their folders, the votes, the files and scripts.
- There are no exceptions to these rules, for no agent and no result. Only the user can change them.
- If decisions disagree: first the user's decision about that rule, then the rule's text, then 'what never happened is no fault' (only for trading events, never for building or auditing). The user's
  decisions are always in cases.json, or in task.md for a build without cases.

## Rollback
No agent rolls back the live folder. A rollback is a release of an earlier version by `tools/release.py`,
only after the user's yes, and the script restarts the trader itself as its last step, if trader/ changed.
The steps are in ROLLBACK.md, read it first.
