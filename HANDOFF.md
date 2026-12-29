# Two-Layer Trader: Handoff

A new session reads this file first, all of it. LIVE trading system, real money. Limit: 10,000 bytes; a text that leaves this file gets a record first.
Then CLAUDE.md (how we work), RULES.md only for the rule IDs you need (16 KB), and `../PLAN.md` (private: what is next, the user's decisions).
IDs such as `ev-061` are records, private, in `../records`: `python tools/records.py show ev-061`. More under "How to find the rest".

## Current state (2026-12-28)
- **r173 is live since 2026-12-27** (O6, X10: one order rule, one share rule). r168 to r171: smaller code, no rule changes. r172 was given up (`../reports/rules1/state/`).
- Agents: `analyst` (cases), `keeper` (guards and words the rules), `reconciler` (a day against the rules), `quant` (studies).
- **Only the sell-off setup buys. Gap-down is ON HOLD** since r154 (RULES.md G0, `fact-026`); its exits, stops and handover keep working.
- No positions, no open orders. Last sell-off signal: 12-10. Closed trades: sell-off 29 (16 won), gap-down 16 (8 won), all modes 339.
- The Robinhood login expires on Tue 12-29 at 15:14 ET: the user logs in before.
- No order has gone out since r164: check the first one in the journal and in the app.
- `python -m trader` (live folder): version, positions, login expiry, results. No account amounts here.

## How we work
- CLAUDE.md counts: no rule change without the user; only the user starts, stops, restarts, pauses,
  resumes or closes the trader; no orders; a blocked command: stop and tell the user.
- Work only in the clone `trader_work/repo`, never in the live folder `two_layer_trader` (the Python `.venv` is there).
- **Drafts:** CLAUDE.md, RULES.md and `.claude/agents/*.md` change only as whole files in `../reports/<build>/draft/`, under their repo path. The scripts use them
  in place of the repo's files.
  A text-only build has no drafts: the files are changed in the clone, staged, and the user approves the protected ones in the lock.
- `gate.py`: first the report folder must be complete: files named in `task.md` (or `not_needed.json` with the reason), records of moved CHANGELOG entries, `opened-files.md`. Then the suite: old
  and new code, each with old and new tests; 16 replays; records check. It measures bug or guard. An old check may only go if it is named (`replaces` in `cases.json`, or `checks.json`) and
  fails on the new code or isn't reached; changed test code needs a reason in `checks.json`. If `trader/` changes: 300, then 5,000 stories with `compare.py`, about 2 hours, not from 15:30 to
  16:05. No rule changed and no bug: any difference is a problem. Else every group needs the rule or case, the number of stories and the user's yes in `differences.json`.
  `gate.py suite`: only the suite, in any copy.
- `audit.py`: after a gate PASS the audit (PASS, FAIL, or NOT FINISHED, which blocks nothing); after a gate FAIL a short check (`check.md`).
- `release.py dev`: a build without drafts, after both PASSes. `release.py main`, only the user, on dev or on a build branch: shows the changed
  sentences, asks for `yes rNN` (trading changes, restart) or `yes` (trading stays), approves them, releases, restarts if `trader/` changed.
- `folder.py` runs by itself: it keeps the six agents in `../reports/<job>/<agent>/`; the message to one is only that path, or "task.md has changed, read it again.", and only in the mode default or accept edits (Shift+Tab), never auto. What it allows needs no yes from the user.
- `compare.py run --old r171 --new r173 --stories 1-300 --name NEW-FOLDER`: both versions play the same made-up stories, the differences in groups, no verdict; not from 15:30 to 16:05
  (13:00 close: 12:30 to 13:05). Results: `../reports/<name>`; what a version did is kept in `../reports/stories-saved`.
- `keep.py`: cost file, backup. `records.py`: records. What the scripts can't catch: `fact-034`, `fact-035`.
- Since, Research, Code, Test and Check of each rule are only in the agents' own RULES.md now, the originals: `../reports/agent-folders/make.py` must not run again.

## Commands (`python -m trader ...`)
- Only the user: `start` (always live), `restart`, `stop`, and the next three:
- `close` cancels open buys and sells everything, at any hour, but only while the trader runs (O10); the setups go on.
- `pause` stops all buys until `resume`, also over a restart; exits and stops go on (B6).
- `resume` ends a pause; without a pause it ends a -15% stop (B2). Both on: a second `resume` for the stop.
- `money`: open questions about deposits and withdrawals (B5); `money deposit`, `withdrawal` or `neither` answers; `money record ...` counts an old one in `report` only.
- `why` (today's picks, orders, exits), `watch` (live feed), `log`, `report`, `status`.
- `test --price 25`: self-tests, only in the clone. `config.yaml` is the user's, never read it; defaults: `common.load_config` (`fact-041`).

## The setups in short (the rules are in RULES.md)
- **Sell-off** (`selloff.py`): list and betas from 8:00 (E2; E3: only stocks that trade 24 hours). SPY at -1% or lower from 15:50 (E1): the 5 highest betas of the
  20 biggest losers (E4), no buy order from 15:57:00 on (E6). Sold on day 5, or day 10 if SPY is under its level at the buy (X1, X2), on a SPY +3% day (X3), or at -20% (X4). Missed sale: X11.
- **Gap-down** (`gapdown.py`, on hold): G1 to G5, X6, X7; handover X5. **P31 must be fixed before the hold is lifted.**
- Size: 1/23 of the account (S1 to S4); ceilings L4; room for a new pick L5. Breakers: B1 to B3. Shares bought by hand: X9, X10; the user does not trade by hand in
  this account (2026-12-23).
- Regular hours only (H1). Evidence: `old-014`, `ev-002`.
- A new setup: evidence first, then module, registry (`setups.SETUPS`, `MAX_OPEN`) and self-tests; the number of slots is chosen again (`fact-021`).
- Exchange calendar (`common.py`) ends with 2027 (`fact-006`).
- **Six rules count but are not in RULES.md yet** (`fact-054`, `chg-059`, `fact-055`): buys are limited to the ask, at most 0.6% above the price used; stops count from
  Robinhood's average cost; a position is gone only after 3 readings without it, also when no sale is due (X12 names only that case); an S&P 1500 list under 1,400 names is refused; betas
  missing for more than half of the 20 biggest losers are read once at 15:50; a stock sold for room is not bought back for 30 minutes.

## Open items (the numbers stay, PROBLEMS.md names item 1; rule changes wait for the user)
1. Watch both setups live against the replays; after about 30 setup trades compare the fill cost and decide the spread cap. Re-run `data/research/review/*.py` monthly.
   **Stop a setup whose rolling 6-month result turns negative.** `ev-061`
2. Re-test the rules tuned on the same 3 years at 20 new signal days each (G3, G5, X4, X5, scale-in); revert what is negative there. `ev-058`, `fact-010`
3. Sell-off replay with the stocks removed from the S&P 1500 (survivorship). `ev-062`
4. Gap-down entry on 1-minute bars: they are no longer collected (r168); a re-run needs new data. `ev-063`
5. Next research: short gap-ups; premarket volume and float. `ev-064`
6. Beta picks (E4) and the +3% exit (X3, the user's exception): re-test after every 5 or so live signals; negative with t <= -2: tell the user. `ev-059`
7. Gap-down comes back only when its rolling 6 months are positive (12-22: negative), P31 is fixed and the user decides. Re-run monthly. `ev-060`
8. After each SPY +3% day: note its driver (by hand, in the user's own list); look at X3 again after 10 NEW rallies with a noted driver. Due: 2026-12-17 (+3.3%). `ev-065`
9. For the user to decide: option D (slots), pattern-day-trader status. `ev-066`
10. Problems P23, P24, P31, P33: PROBLEMS.md; P35, P36: `chg-059`.
## How to find the rest
- `python tools/records.py find "rate limit"`: quotes = the phrase, else each word alone; 20 hits at most; `find stop "group: evidence"` searches one group. No hit: other
  words. Groups: `chg-` builds and decisions, `ev-` research, `fact-` how things work, `old-` rules no longer used.
- A build's record: `chg-r104`. Its working notes: `../reports/<build>/`.
- Code map: `fact-056` (files it names and `trader/` lacks went in r168 to r171). Start with `learnmode.py` (loop, orders, exits), `setups.py`, `selloff.py`, `robinhood.py`, `money.py`, `__main__.py`.
- Research data and its weekly collector: `fact-019`. Suite and replays on a copy: `fact-037`, `chg-031`.
