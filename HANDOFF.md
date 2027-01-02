# Two-Layer Trader: Handoff

A new session reads this file first, all of it. LIVE trading system, real money. Limit: 10,000 bytes; a text that leaves this file gets a record first.
Then CLAUDE.md (how we work), .claude/BUILD.md (the way of every change; before a build or an agent), RULES.md only for the rule IDs you need (16 KB), and `../PLAN.md` (private: what is next, the user's decisions).
IDs such as `ev-061` are records, private, in `../records`: `python tools/records.py show ev-061`. More under "How to find the rest".

## Current state (2027-01-01)
- **r177 is live (since 2027-01-01)**: the command `shadowhold` is back (gone since r168), no rule changes.
- r176: no ceilings and no sale to make room any more (L4, L5 gone, P33 and P43 closed: `chg-085`); short cash: only S3. `python -m trader` shows the version that is live. r175: only names, `learnmode.py` is `engine.py` and its class `Engine`. r174: every share in the account belongs to the trader (X9, S5 gone). r173: one order rule, one share rule (O6, X10). r168 to r171: smaller code, no rule changes.
- Agents: `analyst` (checks a new rule, writes the cases), `reconciler` (a day against the rules), `quant` (studies), `auditor` (one build or one study, PASS or FAIL; only `tools/audit.py` starts it). All six agent files have the same form.
- **Only the sell-off setup buys. Gap-down is ON HOLD** since r154 (RULES.md G0, `fact-026`); its exits, stops and handover keep working.
- 5 positions, all sell-off, bought on 12-31. Last sell-off signal: 12-31. Closed trades: sell-off 29 (16 won), gap-down 16 (8 won), all modes 339.
- The Robinhood login expires on Tue 2027-01-05 at 13:23 ET: the user logs in before.
- The orders of 12-31 were the first since r164, checked against the rules.
- `why` does not show today's picks, only counts; `watch` shows them.
- `python -m trader` (live folder): version, positions, login expiry, results. No account amounts here.

## How we work
- CLAUDE.md counts: no rule change without the user; only the user starts, stops, restarts, pauses,
  resumes or closes the trader; no orders; a blocked command: stop and tell the user.
- Work only in the clone `trader_work/repo`, never in the live folder `two_layer_trader` (the Python `.venv` is there).
- Builds, agents, votes, protected files, gate, audit and release: .claude/BUILD.md. What a script does stands at its top. `gate.py suite`: only the suite, in any copy.
- `compare.py run --old r171 --new r173 --stories 1-300 --name NEW-FOLDER`: both versions play the same made-up stories, the differences in groups, no verdict; not from 15:30 to 16:05 on trading days
  (13:00 close: 12:30 to 13:05). Results: `../reports/<name>`; what a version did is kept in `../reports/stories-saved`.
- The lead is an agent of its own (`.claude/agents/lead.md`): the user starts it in the clone with `claude --agent lead`, or only `claude` (`"agent": "lead"` in `.claude/settings.local.json`).
  Its assistants (`.claude/agents/assistant.md`) do what is not trading, in its folder and with its limits; `log-check.py lead <build>` counts them too.
- The gate tests the locks: `tools/lock_tests.py` in every build, `tools/lock_stories.py` (made-up stories against `lead_check.py`) when one of their files changes. Every new hole becomes a test.
- `keep.py`: cost file, backup. `records.py`: records. What the scripts can't catch: `fact-034`, `fact-035`.
- Since, Research, Code, Test and Check of each rule are only in the agents' own RULES.md now, the originals: `../reports/agent-folders/make.py` must not run again.

## Commands (`python -m trader ...`)
- Only the user: `start` (always live), `restart`, `stop`, and the next three:
- `close` cancels open buys and sells everything, at any hour, but only while the trader runs (O10); the setups go on.
- `pause` stops all buys until `resume`, also over a restart; exits and stops go on (B6).
- `resume` ends a pause; without a pause it ends a -15% stop (B2). Both on: a second `resume` for the stop.
- `money`: open questions about deposits and withdrawals (B5); `money deposit`, `withdrawal` or `neither` answers; `money record ...` counts an old one in `report` only.
- `why` (today's orders, exits, the picks only as counts), `watch` (live feed, with the picks), `log`, `report`, `status`.
- `shadowhold` (since r177 again): shares the user sold himself, with `close` or in the app, followed as if kept; `--verbose`: each stock. Reads files and Yahoo only, never sends an order.
- `test --price 25`: self-tests, only in the clone. `config.yaml` is the user's, never read it; defaults: `common.load_config` (`fact-041`).

## The setups in short (the rules are in RULES.md)
- **Sell-off** (`selloff.py`): list and betas from 8:00 (E2; E3: only stocks that trade 24 hours). SPY at -1% or lower from 15:50 (E1): the 5 highest betas of the
  20 biggest losers (E4), no buy order from 15:57:00 on (E6). Sold on day 5, or day 10 if SPY is under its level at the buy (X1, X2), on a SPY +3% day (X3), or at -20% (X4). Missed sale: X11.
- **Gap-down** (`gapdown.py`, on hold): G1 to G5, X6, X7; handover X5. **P31 must be fixed before the hold is lifted.**
- Size: 1/23 of the account (S1 to S4). Breakers: B1 to B3. Every share in the account belongs to the trader: X9, X10 (user, 2026-12-30).
- Regular hours only (H1). Evidence: `old-014`, `ev-002`.
- A new setup: evidence first, then module, registry (`setups.SETUPS`, `MAX_OPEN`) and self-tests; the number of slots is chosen again (`fact-021`).
- Exchange calendar (`common.py`) ends with 2027 (`fact-006`).
- **Five rules count but are not in RULES.md yet** (`fact-054`, `chg-059`, `fact-055`): buys are limited to the ask, at most 0.6% above the price used; stops count from
  Robinhood's average cost; a position is gone only after 3 readings without it, also when no sale is due (X12 names only that case); an S&P 1500 list under 1,400 names is refused; betas
  missing for more than half of the 20 biggest losers are read once at 15:50.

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
10. Problems P24, P31, P40 to P42, P44 to P48: PROBLEMS.md; P35, P36: `chg-059`. P47 (the money of an open buy counted as free, against S6) gets its own build after r176 (user, 2026-12-31).
## How to find the rest
- `python tools/records.py find "rate limit"`: quotes = the phrase, else each word alone; 20 hits at most; `find stop "group: evidence"` searches one group. No hit: other
  words. Groups: `chg-` builds and decisions, `ev-` research, `fact-` how things work, `old-` rules no longer used.
- A build's record: `chg-r104`. Its working notes: `../reports/<build>/`.
- Code map: `fact-056` (files it names and `trader/` lacks went in r168 to r171; its `learnmode.py` is `engine.py` since r175; `shadowhold.py` is back since r177). Start with `engine.py` (loop, orders, exits), `setups.py`, `selloff.py`, `robinhood.py`, `money.py`, `__main__.py`.
- Research data and its weekly collector: `fact-019`. Suite and replays on a copy: `fact-037`, `chg-031`.
