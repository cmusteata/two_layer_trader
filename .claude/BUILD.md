# .claude/BUILD.md: the way of a change

Every sentence here is the user's decision, like those in CLAUDE.md: it changes only with the user's yes.

## A rule changes

One build changes one rule. The lead goes on by itself from step to step. It stops where the table names the user, where this file asks for the user's yes, after a FAIL,
a BREACH or a REJECT that goes to the user, when something is blocked, and at 1.5 times its estimate.

| Step | Who | Gets | Delivers | If yes | If no |
|---|---|---|---|---|---|
| 1 | user | | what should change | 2, or 3 if it isn't about trading | |
| 2 | quant, if it is about trading | the question; the price files and old studies of it, with their stock list; its Python command | PROVEN or NOT PROVEN. The lead recalculates the main numbers | 3 | the user decides |
| 3 | lead, together with the user | the rule, the change in the user's words | the new sentence; after both AGREE the lead writes the row in RULES.md | user and lead both say AGREE: 4 | the rule stays as it is |
| 4 | analyst | the new sentence and the rules it works with | first the check of the sentence: one meaning, no conflict with the other rules, ACCEPT or REJECT. After ACCEPT `instructions.json` with the solution. The lead runs `cases.py hide` | 5 | REJECT of the sentence: 3 |
| 5 | tester and builder, separately and without the solution | the instructions; the tester the existing tests, the builder the existing code | ACCEPT with their own results, or REJECT. The tester names the old tests that go or change. The lead runs `cases.py compare` | both ACCEPT, all three results the same: 6 | different, or the first REJECT: 4. The second: straight to the user |
| 6 | user | the cases, one line each, and the old tests that go or change, together | yes or no | 7 | the user decides |
| 7 | tester and builder | the word to start | the tests with `checks.json`; the code; each also the rule's row in its own RULES.md | 8 | to the user |
| 8 | lead | their finished work | puts it together unchanged, checks the log | 9 | a BREACH: to the user |
| 9 | `gate.py` | everything staged | PASS or FAIL, and the type of each case, bug or guard | 10 | the short check (`audit.py`), then the user |
| 10 | `audit.py`, once | the report folder | PASS, FAIL or NOT FINISHED | 11 | FAIL or NOT FINISHED: to the user |
| 11 | user | the results, the diff of every protected file, the command to approve it | approves. The lead runs `release.py dev` | 12 | the user decides |
| 12 | user | | `release.py main`, in a terminal window in the clone's folder: GitHub and the live folder; if `trader/` changed, the user restarts the trader afterwards | the lead confirms with `python -m trader` that the new version is RUNNING | |

- Step 3, how a rule is worded: Reason like an expert trader: what does it do with real money on a trading day, is it right? Word it like a lawyer: one meaning, as few
  words as possible, every number says from when it counts, no conflict with the other rules.
  For the next time a rule is worded, today's rules stay as they are: one word, one meaning, defined once at the top of the global RULES.md. A rule uses only those words and rules that come before it. As few words as possible, same meaning. A missing word is added at the top with the user's yes.
- If one word of the instructions changes, steps 4 to 6 count again for it: both must accept the same text.
- A case for a changed sentence that the gate measures as guard needs the user's yes.
- Any other REJECT, a FAIL or a BREACH stops everything. After a FAIL the user decides, and nobody suggests another round.
- If `trader/` changes, the gate also plays stories: about 2 hours, not from 15:30 to 16:05 on trading days. Then every group of differences needs the user's yes (`differences.json`).

## The shorter ways

- **A fault without a rule change** (the code doesn't do what the rule says): from step 4, with the rule as it stands.
- **Names only:** `task.md` instead of cases, and a script shows that the new files are the old ones with the names swapped, byte for byte. Then from step 7.
- **Texts and scripts** (nothing in `trader/`, no rule): `task.md` with the order word for word instead of cases. It goes through by itself: the lead goes on to the end and
  stops once, before the release. Earlier only if a command is blocked, gate or audit says anything but PASS, the order contradicts itself, or at 1.5 times its estimate. What the order doesn't
  cover stays as it is and is listed at the end. Gate and audit as in steps 9 and 10; if only `.md` files change (not RULES.md), `release.py dev` asks for neither. Then 11 and 12.
- A rollback: ROLLBACK.md.

## The lead

- The user starts it in the clone with `claude --agent lead`. What it may do stands in `.claude/agents/lead.md`, and `.claude/lead_check.py` enforces it, both from the
  approved copies.
- It passes the user's orders on word for word and talks to the analyst, auditor, quant and reconciler, never to the tester or the builder. Until a script does it, it
  starts these two, only with the analyst's text. It runs the scripts. It words a rule only together with the user. It writes no cases, tests or code, unless the
  user orders it for a build that changes only texts and scripts, never trader/ and never a rule. There its assistants write them.
- Its assistants do what is not trading, in its folder: the papers, and in builds for scripts also the script and its tests, each by another assistant. What counts
  for the lead counts for them. They start no agent and don't run audit.py or release.py.
- It makes the agents' folders and saves their answers. It copies the analyst's cases, with the user's yes, into `cases.json`, the names of the removed checks into its field
  `replaces`, and the tester's `checks.json`, all unchanged. It writes `opened-files.md` (the files tester and builder opened), CHANGELOG.md, HANDOFF.md and `message.txt`.
- After each job it checks the log with `tools/log-check.py`. Anything outside these rules is a BREACH: the work is not used, whatever its result. So is using another agent's work, or a statement
  that the log or the files disprove.
- The auditor's reports go only to the lead, never to the tester or the builder.

## The agents' folders

- Every agent works in its own folder, `../reports/<build>-agents/<agent>/`, made by the lead, all copies: `task.md`; `global/RULES.md`, the global one, with a rule change always
  with the new text; `RULES.md`, its own, from `<its name>/RULES.md`; and what the table says. Not in the build's report folder: the auditor would see it. The reconciler gets
  the live records, copied after the close. The originals are never moved. The auditor reads the repo until its script changes.
- Every file that `task.md` or the instructions mention is in the folder, and only what the task needs. Everything an agent needs to know, also the start, is in its
  `task.md`, never in the message. The chain has no command line. `folder.py` enforces the folders and the message.
- Each agent writes the changed row of its own RULES.md; the lead asks analyst, quant, reconciler and auditor for theirs only if it changes.
  These four can't write their row themselves: the lead writes it, word for word from what they answer.
- Each new round of an agent gets a new folder, `<build>-agents-2` and so on. Nothing is overwritten, except a corrected `checks.json` in the report folder.

## An agent raises a problem

- The lead first writes down its own opinion, then asks the first two of reconciler, quant, analyst who neither raised it nor wrote the work. Both get only the problem
  and its proof, word for word. They answer ACCEPT (it stays) or REJECT, with proof. No proof, no vote: ask the next one. If the lead raises it, all three vote, but never the
  one who wrote the work.
- Two ACCEPT: the lead closes it and gives the user one line. Two REJECT or too few votes: the user gets one page with who raised it, the proof and the decision to make. Both
  show every vote, also those that did not count and why. A closed challenge stays closed without new proof.
- A FAIL or BREACH stands and always goes to the user, the vote is only on the cause. A vote never replaces a missing AGREE or acceptance: that goes to the user.

## The files and scripts of a build

- Work in the clone, on a branch `build/<name>` from dev. Nobody commits, merges, tags or pushes by hand: `release.py` does that. The report folder is `../reports/<name>/`.
- The scripts run with `../../two_layer_trader/.venv/Scripts/python.exe`. What each one does and needs stands at its top: `cases.py`, `gate.py`, `audit.py`, `release.py`,
  `folder.py`, `log-check.py`, `lock_tests.py`, `lock_stories.py`. An old check that goes needs both: `replaces` in `cases.json` and a reason in `checks.json`; one that only changes needs the reason.
- Before the gate: an entry at the top of CHANGELOG.md (version, date, what changed and why); HANDOFF.md as the system now is ("Current state" with the latest numbers from
  `python -m trader` and `why`, "Open items" without the closed ones, the others keep their numbers); every text the change makes outdated; the commit message
  (`rNN: <summary>`, without a link to the session) in `message.txt`; then `git add -A`. A text that leaves CHANGELOG.md or HANDOFF.md gets a record first.
- Protected files (CLAUDE.md, every RULES.md, `.claude/` with this file, `tools/lock.py`) change in the clone, staged, and the user approves them in step 11 with the codes of `lock.py show`.
  A build that gets an audit never changes `auditor.md`.
- All text files end their lines with \n, also on Windows. Nothing new may work only on Windows or only on Linux.
