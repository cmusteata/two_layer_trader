What a rule is, only the global RULES.md says.

- Tests are checks in `trader/selftest.py`, named by their text or function.
  Every rule also has a worked example, "(example ID)", calculated by hand from its text: a changed rule needs a new one only if
  the numbers of the old one are no longer right.

## Size and position limits

| ID | Test |
|---|---|
| S1 | "(r107) equal dollars per pick", `r174_tests` "(r174)" checks C1, C2 |
| S2 | "(r107) pick size", "rounded down but an exact fit is kept" |
| S3 | "low cash: buys only what the cash covers" |
| S4 | "(r122) while sell-off positions are open" |
| S6 | `r157_tests` "(S6...)", "(r174) [C3]" |
| S7 | `r162_tests` "(r162, S7...)" |
| L1 | "(r110) nothing bought before 9:30", "same day: gap-down buys at 9:35" |
| L2 | "(example L2)" |
| L3 | "same day: gap-down buys at 9:35" |
| L4 | "(r105) setup buys respect the hard ceilings", "(r107) a $60 max position" |
| L5 | "(r108) no cash for a new signal" |

## Sell-off setup: signal, picks, entry

| ID | Test |
|---|---|
| E1 | "signal SPY <= -1%", "SPY only -0.6%", "(r161, E1)" |
| E2 | "(example E2)" |
| E3 | "a stock Robinhood does not trade 24 hours (Z1)", "15:50: Z2", "(r159, E3/X5)" |
| E4 | "(r137) picks", "same day: gap-down buys at 9:35" |
| E5 | "sell-off at 15:50 with a quote batch rejected", "gap-down: with a quote batch rejected", "(r155, E5)", "(r155, E5/E6)" |
| E6 | "same day: gap-down buys at 9:35" (15:45: none), "(r155, E6)", "(r155, E4/E6)", "(r166)" checks C19, C25 to C30, C32, C33 |

## Gap-down setup: signal, picks, entry

| ID | Test |
|---|---|
| G0 | "(r154, G0)", "(r154, X6/X7)" |
| G1 | "market signal: SPY open <= -0.5% only", "(r143) SPY's gap is decided once" |
| G2 | "20-day range from daily rows" (the 200 limit: "(example G2)") |
| G3 | "market signal: SPY open <= -0.5% only" |
| G4 | "market signal: SPY open <= -0.5% only" |
| G5 | "(r110) nothing bought before 9:30", "buy window 9:30-9:38 only" |

## Orders (both setups)

| ID | Test |
|---|---|
| O1 | "(example O1)", "(r159, O1...)" |
| O2 | "quotes complete: signal; the first buy (Z1, highest beta) is rate-limited", "(r166)" checks C17 to C24, C31 |
| O6 | `r173_tests` |
| O3 | "(r107) partial fill of a setup buy", "(r166)" checks C1 to C7, C14, C15 |
| O4 | "(r141)" checks, "(r166)" check C16 |
| O5 | "sell limit (r132)" |
| O9 | `r164_tests`, "(r174)" checks C4, C5 |
| O10 | `r165_tests` |

## Exits and stops

| ID | Test |
|---|---|
| X1 | "exit: -20% stop any day", "sold near the close 5 trading days after" |
| X2 | "(r121) day 5 with SPY below", `x2_tests` "(X2)" |
| X3 | "(r137) rally exit", "(r137) live wiring", `x2_tests` "(X3)" |
| X4 | "exit: -20% stop any day", "-20% stop: L2" |
| X5 | "same day: gap-down buys at 9:35", "early close (11-27)" |
| X6 | "exit: held to 15:55", "held through a -7% dip", "(r159, X6, P5)" |
| X7 | "exit: held to 15:55", "held through a -7% dip" |
| X8 | "Friday flatten (15:50 and 19:45)", "weekend rule on the last trading day", "(X6/X8)", "(r174) [C6]" |
| X9 | `manual_tests`, `r174_tests` |
| X10 | "shares added by hand to a sell-off position", `r173_tests`, "(r174) [C28]" |
| X11 | `r164_tests` |
| X12 | `r165_tests` |

## Crash breakers and hours

| ID | Test |
|---|---|
| B1 | "day breaker", "(r174)" checks C8, C29 |
| B2 | "peak breaker", "(B2)", "(r174) [C29]" |
| B3 | "account guard: one low reading only pauses buys" |
| B5 | `r163_tests` "(r163) [C1]" to "[C43]", "(r174) [C28]" |
| B6 | `r165_tests` |
| H1 | "SPY only -0.3%: no buys", "held through after hours" |
| H2 | "held through after hours", "under the stop: not sold after hours", "(r174) [C9]" |
| H3 | `calendar_tests` |
