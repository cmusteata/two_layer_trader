What a rule is, only the global RULES.md says.

What the user already decided and is not a fault (from "Open problems" in the global RULES.md):

- P2 (X6 against X8): behaviour kept by the user on 2026-12-22, texts corrected, a test for each in r156.
- P3 (B2 against its research): behaviour kept by the user on 2026-12-22, texts corrected, a test for each in r156.
- P4 (S1, B1, B2: evidence older than the picks): re-run on 2026-12-22, results below, no number changed (user).
- P5 (X6, X7 after hours): behaviour kept by the user on 2026-12-22, written into the rules, tested.
- P7 (S4, L4, X8: no research): re-run on 2026-12-22, results below, no number changed (user).
- P12 (X2, SPY unknown on day 5): behaviour kept by the user on 2026-12-22, written into the rules, tested.
- P27: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P28: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P29: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P30: closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.
- P34 (an unanswered order together with a trade by hand): closed in r173 (user, 2026-12-26), O6 and X10 replaced the rules they describe, also O7, O8 and B4.

The rules that are live without a passing test:

- **Status:** `tested` = passed on history (paired t >= 2 or the setup's own test, both halves agree); `user` = the user's
  decision, no passing test; `unproven` = tested, below the bar, live anyway; `safety` = protects against bad data or
  broken orders, not a return claim; `MISMATCH` / `untested` = see "Open problems" (P numbers) below.

## Size and position limits

| ID | Status |
|---|---|
| S4 | user (no measurable effect, t 0.9 without it) |
| S5 | user |
| S6 | user (2026-12-22, 2026-12-23, 2026-12-26) |
| S7 | safety; user (2026-12-22) |
| L4 | user (100% / 100%); 25% / 50% tested worse (t -4.6) |
| L5 | user |

## Sell-off setup: signal, picks, entry

| ID | Status |
|---|---|
| E1 | tested; decided once: user (2026-12-22) |
| E3 | user |
| E6 | tested (at the close); price age: user; end 15:57:00: user (2026-12-24), unproven |

## Gap-down setup: signal, picks, entry

| ID | Status |
|---|---|
| G0 | user |
| G3 | unproven (t 1.1 vs -2%) |
| G5 | unproven (user's choice, t 1.1) |

## Orders (both setups)

| ID | Status |
|---|---|
| O2 | safety; accepted, then rejected: user (2026-12-24) |
| O6 | user (2026-12-26) |
| O3 | safety; user (2026-12-24) |
| O5 | safety; refused, rate limited: user (2026-12-23) |
| O9 | safety; user (2026-12-23) |
| O10 | user |

## Exits and stops

| ID | Status |
|---|---|
| X2 | tested; trader off, price unknown: user (2026-12-22) |
| X3 | user (t 1.5) |
| X4 | unproven (insurance) |
| X5 | unproven (user, t 1.3) |
| X8 | user (kept 2026-12-22), unproven (11 days, t 0.6) |
| X9 | user |
| X10 | user (2026-12-26) |
| X11 | user (2026-12-23), untested |
| X12 | user |

## Crash breakers and hours

| ID | Status |
|---|---|
| B2 | safety (insurance: costs a little if resumed within days, t -1.5 to -1.8; a lot if never resumed, t -4.3); user (kept 2026-12-22) |
| B5 | user (2026-12-23) |
| B6 | user |
| H1 | user |
| H2 | user |
