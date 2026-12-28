What a rule is, only the global RULES.md says.

- Research scripts are in `data/research/` (`rv/` = `data/research/review/`; results in the `.out` file next to each; not
  in git).
- Any new setup or pick list that holds overnight takes only stocks that
  Robinhood trades 24 hours. For the sell-off this is RULES.md E3.

## Size and position limits

| ID | Research |
|---|---|
| S1 | `rv/size_now.py`, `rv/p4_run.py` (20 to 35 slots: same return per drawdown) |
| S2 | `rv/size_expensive.py`, `rv/size_cap.py` |
| S3 | `rv/size_expensive.py` (same cut) |
| S4 | `rv/p4_run.py`, `rv/p4_extra.py` |
| S5 | none needed |
| S6 | none needed |
| S7 | none needed |
| L1 | `rv/gd_retest.py`, `rv/so_npicks.py` |
| L2 | `rv/cap.py` |
| L3 | `rv/two_tests.py`, `rv/gd_add_so.py` |
| L4 | `rv/p4_run.py`, `rv/p4_extra.py` |
| L5 | `rv/swap_rule.py`, `rv/day5_odds.py` (never fired at 1/23) |

## Sell-off setup: signal, picks, entry

| ID | Research |
|---|---|
| E1 | `edges.py`, `edges2.py`, `rv/so_daily.py` |
| E2 | `rv/so_daily.py` |
| E3 | `rv/so_24h.py` (no cost found) |
| E4 | `rv/r137_retest.py` |
| E5 | `rv/dec10_replay.out` |
| E6 | `rv/so_daily.py`, `rv/scale_in5.py` |

## Gap-down setup: signal, picks, entry

| ID | Research |
|---|---|
| G0 | `rv/gd_1124.out` |
| G1 | `daytest.py`, `rv/gd_retest.py` |
| G2 | `daytest.py`, `rv/size_expensive.py` |
| G3 | `gapsweep.py`, `rv/gd_hourly.py` |
| G4 | `daytest.py`, `rv/gd_npicks.py` |
| G5 | `rv/drop_or_time.py`, `rv/first5_rh.py`, `timing.py` |

## Orders (both setups)

| ID | Research |
|---|---|
| O1 | `rv/spread_cap.py` (no old quotes; estimate only) |
| O2 | none needed |
| O6 | none needed |
| O3 | none needed |
| O4 | none needed |
| O5 | none needed |
| O9 | none needed |
| O10 | none |

## Exits and stops

| ID | Research |
|---|---|
| X1 | `rv/so_daily.py`, `rv/hold_curve.py` |
| X2 | `rv/hold_streak.py` (t 2.1), `rv/ext_recheck.py` |
| X3 | `rv/rally_exit.py`, `rv/r137_retest.py` |
| X4 | `rv/so_daily.py`, `rv/so_vol.py` |
| X5 | `rv/handover.py`, `rv/handover_r137.py` |
| X6 | `daytest.py`, `rv/time_at_risk.py` |
| X7 | `rv/gd_retest.py`, `rv/gd_stop.py` |
| X8 | `rv/p7_weekend.py` |
| X9 | none |
| X10 | none |
| X11 | none |
| X12 | none |

## Crash breakers and hours

| ID | Research |
|---|---|
| B1 | `rv/p4_run.py`: reached twice, 1994-2026 (`rv/pf_guard.py`, 2 years: never) |
| B2 | `rv/p4_run.py`: reached 10 times, 1994-2026, buying resumed after 1 or 5 days (`rv/pf_guard.py`, 2 years: never; it lets buying start again by itself) |
| B3 | none needed |
| B5 | none needed |
| B6 | none |
| H1 | live and replay losses outside regular hours (`old-014`, `ev-002`) |
| H2 | none |
| H3 | none needed |
