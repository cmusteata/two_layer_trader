What a rule is, only the global RULES.md says.

What the user already decided and is not a fault (from "Open problems" in PROBLEMS.md and the record `chg-083`):

- P2 (X6 against X8): behaviour kept by the user on 2026-12-22, texts corrected, a test for each in r156.
- P3 (B2 against its research): behaviour kept by the user on 2026-12-22, texts corrected, a test for each in r156.
- P4 (S1, B1, B2: evidence older than the picks): re-run on 2026-12-22, results in PROBLEMS.md, no number changed (user).
- P5 (X6, X7 after hours): behaviour kept by the user on 2026-12-22, written into the rules, tested.
- P7 (S4, L4, X8: no research): re-run on 2026-12-22, results in PROBLEMS.md, no number changed (user).
- P12 (X2, SPY unknown on day 5): behaviour kept by the user on 2026-12-22, written into the rules, tested.
- P27: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P28: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P29: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P30: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P34 (an unanswered order together with a trade by hand): closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.

The rules that are live without a passing test:

It is known that these have no proof. Whether the code does what the rule says is checked all the same.

- **Status:** `tested` = passed on history (paired t >= 2 or the setup's own test, both halves agree); `user` = the user's
  decision, no passing test; `unproven` = tested, below the bar, live anyway; `safety` = protects against bad data or
  broken orders, not a return claim; `MISMATCH` / `untested` = see "Open problems" (P numbers) in PROBLEMS.md.

| ID | Status |
|---|---|
| G3 | unproven (t 1.1 vs -2%) |
| G5 | unproven (user's choice, t 1.1) |
| X3 | user (t 1.5) |
| X4 | unproven (insurance) |
| X5 | unproven (user, t 1.3) |
| X8 | user (kept 2026-12-22), unproven (11 days, t 0.6) |
| S4 | user (no measurable effect, t 0.9 without it) |
| E6, only the end at 15:57 | end 15:57:00: user (2026-12-24), unproven |
