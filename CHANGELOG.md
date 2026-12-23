# Changelog

## Build tools (2026-12-23, after r164, no version change: no trading code changed)
`tools/records.py`, new (user): the old text of HANDOFF.md, CHANGELOG.md and PLAN.md will move, word for word, into small files ("records") outside the repository. The tool finds, shows, adds and checks them; `check` finds lost lines, changed records, broken links, missing index lines, account numbers and keys, and text files over 10,000 bytes. Files that are not split yet may not grow; PLAN.md only gives a note until all its old lines are cut. `tools/gate.py` runs this check and the 16 replays on the new code, and fails if one is bad. `tools/release.py dev` runs the check for every build, also text-only; for a rollback it only prints the faults. `tools/keep.py backup` copies the records too, and none of them if the records folder has a fault, so that a good copy is never overwritten by a damaged one.

## r164 (2026-12-23)
P17 to P22 (user). Orders, restarts and the state file.
- O8, new: every order is saved with an own `ref_id` before it goes out. Before, the picks of a round were saved only at its end: killed in the middle, the trader took them for manual shares without the day-5 exit and bought up to 5 more. Now it looks every order without an answer up after a restart, before anything is bought or that stock is sold. An order is the trader's by its number or `ref_id`; the user's own orders marked `agentic` are no longer taken for the trader's. A sale never fails because of the `ref_id`: refused because of it, it is sent again at once without it; after any other refusal or two lost sales the next one goes without it. A buy goes again without it only after a clear refusal that names it, once; the other picks of the signal then go without it. "Already used" is looked up, not sent again. Whether Robinhood keeps the `ref_id` is proved only by its order list, never by the reply to an order; another `ref_id` in the list wins for good, also over an earlier proof (saved, told once).
- O6: a buy given up is looked for to the end of its 15 minutes, also when the user buys that stock by hand meanwhile (manual). Before, the search ended there: an open order was never cancelled, and its shares missed the setup's exits. An open rest of a late order is cancelled until it is listed as ended.
- O7, new: a sale without an answer is looked up like a buy (O6). Before, it counted as failed and was sent a second time without a look.
- Trade records: each trade gets the share count of its own sale (two rare cases are still open: P29, P30). Until r163, trades recorded as sold by hand may have a wrong share count, and so a wrong profit or loss: the count of a sale of another stock that was still open or without an answer. Old records are not corrected.
- O5: a sale is sent again only when the old one is listed as cancelled, and only for the shares not sold yet. The record names the real wait (P21). One list of open and one of ended order states, from Robinhood's tool text: `partially_filled_rest_cancelled` has ended (its shares are booked, the rest is sold), an unknown state counts as open and is told once. The price of a sale by hand is the average fill price, no longer the order's limit.
- X11, new: a sale missed at the close is made at 15:50 on the next trading day (a stop from 9:30), and the user is told.
- O9, new: `learn_state.json` is never written in place and has a copy (`learn_state.copy.json`). Unreadable: set aside, the copy is used, no setup buys that day. Not saved: nothing is bought, sales go on.
- L4: an open buy counts with its whole order once. L5: one sale for room at a time. X9: 4 decimals for a stop under $1. S6: also after a sale without an answer.
- RULES.md: P17 to P22 closed, P24 (`guard.json` unreadable), P25 (a buy whose cancel fails), P26 (the open rest of a found buy), P27 (an open sale forgotten when the shares turn out to be the user's), P28 (a rejected buy that can claim shares bought by hand), P29 and P30 (two cases of a wrong share count in the record of a sale by hand), P31 (a gap-down buy cut off by a kill loses its place among the picks; to be fixed before the hold on gap-down is lifted), P32 (`close` forgets a buy that is still open: check the Robinhood app after every `close`), P33 (a buy waiting for room is cut or skipped after 20 seconds) and P34 (trading a stock by hand while the trader has an open or unanswered order in it: the added shares can become manual, in one case worse than in r163) new, not fixed here. The log-analyst knows the new files and events.

## Build tools (2026-12-23, after r163, no version change: no trading code changed)
`auditor.md` (user): limit 250k tokens instead of 80k, which was too little for r164. Fixed order of work: order code, exits and state file, new tests, texts. "Not finished" stays a FAIL, now with a list of what was not read.

## r163 (2026-12-23)
P14 (user). B5, new: deposits and withdrawals. Before, a deposit raised the peak like a gain and could hide a loss from the breakers, a withdrawal looked like a loss, and `report` counted a deposit as profit. Now each guard check compares the change in cash with the shares bought and sold (`trader/money.py`). Money that no trade explains does not raise the peak; from 1% of the account the status asks what it was. `python -m trader money deposit | withdrawal | neither` answers: the peak and the day's start shift by the amount (not one that already contains it), the order ceilings are recalculated, and `report` adds it to the starting amount. An answer never ends a breaker stop. `money record` counts an old deposit in `report` only. An error in this code never stops exits or the guard; the peak is then not raised. RULES.md: row B5, P14 closed, P23 new (a large purchase by hand looks like a loss; not fixed here). The log-analyst checks deposits before sizes and breakers.

## Build tools (2026-12-23, no version change: no trading code changed)
`tools/audit.py`, new: the only way to start an audit. It runs the auditor as a separate session on the user's Pro login, without the API key, and refuses any other login; the session can write only its own audit file. `tools/keep.py`, new: the cost file and the backup of PLAN.md to OneDrive. `tools/gate.py`: runs the check that the real records are untouched too (707 checks, as in the suite), better advice when dev moved on, a wrong name under `replaces` fails, `task.md` counts for a build without cases. `tools/release.py`: says ROLLBACK only when the version number goes down, names an audit file with an unclear first line. The build routine in CLAUDE.md no longer has commits, tags or pushes by hand; a deny rule blocks the release to main for Claude. RULES.md, text only: S4 and X9 say what the user decided, P19 to P22 are new open problems for the build of P17 and P18.

## Build tools (2026-12-22, no version change: no trading code changed)
New helper agents `builder` and `auditor`; the tester works from a case file. `tools/gate.py` runs each new test on the old and the new code. `tools/release.py` commits, merges and pushes a build only with a gate PASS and an audit PASS for exactly that diff; main and the live folder only after the user's typed yes. It never starts, stops or restarts the trader. A rollback is now a release of an earlier version (CLAUDE.md).

## r162 (2026-12-22)
P15 and P16 (user). O6, new: a buy order without an answer (timeout, broken connection, server error) no longer counts as rejected. It keeps its place among the 5 picks and nothing else is bought until Robinhood's order list was read: listed = a pick like any other, with its exits (before: a sixth stock was bought and the first one taken over as a manual position without the 5-day exit); not listed at two readings = the other picks go on; still not listed 2 minutes after the error, and no shares = the next pick is bought in its place (an order that arrives even later is cancelled if not filled; the user's own orders are never touched). Not found out within 90 seconds: the user is told, the other picks are bought, no replacement. S7, new: an account reply without the cash figure is read again and never used for a size. Before, such a reply just before the order gave a pick of 1 share, or a size from the buying power or another tool's figure. Also (user): every start, restart and stop writes an `asked` record (Windows user, programs above, command line; unknown words hidden), and at the start the trader shows branch and commit and warns if the folder is not on main or has uncommitted changes; it never refuses to start because of it. RULES.md: O6 and S7 added, O2 worded to match, P15 and P16 closed. Found by the independent review and fixed: the position ceilings stayed at the settings' starting values when the account could not be read at the start; an order not sent because of a pending login rested the stock for an hour. New file `trader/whoasked.py`. Tests: 69 new, 707/707; the bug tests fail on r161. December 10 and normal-day replays 5 of 5, also with the first, third or fifth order timed out, arrived or not.

## r161 (2026-12-22)
Sell-off signal decided once (E1, user). SPY was tested again on every loop, also after the picks were ranked: back above -1.0% between two buys ended the buying (`selloff_no_signal`). Since r157 every buy waits until the account shows the one before, so 5 picks can take 30 seconds or more instead of 5 (replay of 12-10 with SPY recovering: 1 or 2 of 5 bought; now 5). One condition in `selloff.run`; tests for the recovery, no signal at -0.95%, yesterday's signal and a restart at 15:52. RULES.md: E1, new open problems P15 (order timeout) and P16 (account reply without cash), found by the review of r153-r160.

## r160 (2026-12-22)
Texts and records only, no trading rule changed (P8, P9 of RULES.md, user). Texts: the description at the top of `selloff.py` names the current picks and exits; the evidence for the beta picks is one number everywhere (+0.53%/signal, t 2.9, 1,066 signals); an order for loser number 21 or later no longer says "of the 20 biggest losers". No longer logged while only the setups trade: `rollover` and `positions_reduced` (old momentum mode, no effect on setups). New records for the daily audit: `cash` on buy orders (S3), `limit` and `bid` on sell orders (O5), `selloff_skip` / `gapdown_skip` "already held" (L3), and the new file `data/<mode>/lists.jsonl` with the names of the 8:00 lists (E2, G2) and the full loser ranking, also when no buy goes through (E4). RULES.md: results of the P4 and P7 research (no number changes); both breakers have been reached on the longer history (B1 twice, B2 10 times, 1994-2026); P14 added (deposits). Tests: 10 new.

## r159 (2026-12-22)
Open problems of RULES.md (user decisions 12-22). S4/P13: the slot is locked when the first pick of a signal is bought (or handed over); before, after a signal that bought one stock it could still grow. O1: spread unknown = the quote is read once more, still unknown = next pick; it used to be bought. A rate limit on that reading: same pick on the next loop, now also in the gap-down setup (O2). E3/X5: a gap-down pick whose 24-hour status is not confirmed is not handed over but sold that day. Written down and tested, code unchanged: X2 (SPY's price or entry level unknown on day 5: sold, P12) and X6/X7 (unsold at 16:00: sold after hours, P5). The new tests fail on r158.

## r158 (2026-12-22)
No trading rule changed. Self-tests: one worked example per rule of RULES.md (`worked_example_tests`, 46 rules), calculated by hand from the rule's text and run through the trader's own loop with a pretend broker; a rule without an example fails the suite. First tests of the 0.6% spread cap (O1), the $20M / $5 list filter (E2), the 200-stock limit (G2) and "no limit on open positions" (L2). Found: the slot is locked only from the second pick on (S4), so after a signal that bought one stock it can still grow; not fixed, RULES.md P13. The setting that keeps a setup from buying is now `setups.ON_HOLD` (user), so it no longer shares its name with the control file; status, banner and `started` line say "ON HOLD since".

## r157 (2026-12-22)
P11, old cash after an order (user). Cash and positions shared one timer, so after an order one of them could be up to 30 seconds old: the next pick was sized on an account one pick too low, the next loop read it one pick too high (and could record that as the guard's peak), and right after sales it read too low by everything sold. Now both are read together after every order, and until both show it there is no new setup buy, no guard decision and no new peak; after 30 seconds the newest reading is used and logged (`account_unsettled`). Money of a buy not filled yet is not free cash but counts in the account. An order that ends in an error also forces a new reading. RULES.md: S6 added, P11 closed. December 10 and normal-day replays 5 of 5, now all picks on the same slot; with cash arriving 2.5 seconds late, the five buys take until 15:50:34 (normal) and 15:51:22 (December 10 limit). Tests: 15 new, 569/569.

## r156 (2026-12-22)
P1 and P10 (rules audit). Sell-off hold: on day 5 the trader decides once whether to sell or hold to day 10 (SPY under its level at the buy), as the tested rule does. The code asked again on days 6-9 and sold at the first close with SPY back at that level (replay `ext_recheck.out`: -0.16%/signal, t -2.9, 1,066 signals). The decision is stored on the position (`so_extended`) and survives a restart. Trader off at the day-5 close (user): decided from SPY's closing price of day 5; a sale then follows at 15:50 on the first day back. `shadowhold` makes no second look either and follows the SPY +3% exit. P2 and P3: behaviour kept (user), texts corrected (gap-down sold from 15:50 before a weekend or holiday; the peak breaker stays off until `resume` even above the line), a test for each. RULES.md: X2, X3, X6, X8, B2 updated; P1, P2, P3, P10 closed; P12 added. Tests: 33 new, 554/554; December 10 and normal-day replays 5 of 5.

## r155 (2026-12-22)
Sell-off buys under a rate limit. Replaying 12-10 with a fake Robinhood (limit fitted until r148 gave the journal's wrong picks and failed orders: about 15 requests at once, then 0.6 per second) showed that r149-r154 still bought 0 of 5 picks: after every rate limit the quote list started over and never reached 90%, up to `selloff_missed` at 15:57. Now (user 12-22): quotes already read are kept for 90 seconds and only the missing ones are asked for; the picks are ranked once; every buy uses a price read at most 10 seconds before the order, an older one is read again first; a stock without a fresh price is skipped for the next pick; during a rate limit nothing is bought and the same pick is tried on the next loop. While the account guard or a sale that makes room holds buys back, the loop also stops there instead of going down the list. Replay on this code: 5 of 5 by 15:50:58 with the 12-10 limit; a normal day gives the same picks at the same times as r154. RULES.md: E5, E6, O2 updated; P11 added (cash up to 30 s old after an order; not changed). Tests: 9 new, 521/521.

## r154 (2026-12-22)
Gap-down setup PAUSED (user decision P6: its last 6 months are negative). `setups.PAUSED = {"gapdown"}`; `enabled()` leaves paused setups out whatever the config says. Sell-off trades on; slots stay 23; exits, stops and the handover of an open gap-down position keep working. The daily S&P 1500 member-list refresh (needed by the sell-off list) still runs while gap-down is paused. Startup text, banner, `started` line and status show sell-off live and gap-down paused. It comes back only when its rolling 6 months are positive again. Tests: 6 new (SPY open -1.5% gives no gap-down order; sell-off still buys 5 picks at 15:50; an open gap-down position is sold at 15:55 and at -10%); the older gap-down tests run with the pause switched off; the member-list download is faked in all self-tests. 512/512.
Docs: new RULES.md, one row per live rule (research, code, test, check from the records) with the open problems P1-P10; CLAUDE.md makes it the reference; the log-analyst recalculates each day from it and the tester takes expected values from it.

## r153 (2026-12-21)
Pick size rounded DOWN (user 12-21, to match the research): `setups.pick_qty` = account / 23 in whole shares rounded down, at least 1. It rounded to the nearest share, so a pick could cost up to 1.5 slots (12-10: AZZ $123.67 on a $221 slot -> 2 shares, $247; now 1); `size_expensive.py` sizes rounded down. Startup texts: the `started` record's `entries=` said "learning mode (1 share per new position, up to 15 stocks)", the momentum-era rule (that buy path is off while the setups trade); it now names the setup rule (1/23 per pick, whole shares rounded down, at least 1). "Prices: none fresh yet" at every start only meant there is no fixed stock list (setups pick their own); it now says so. Banner: 1/slots from config, "rounded down, at least 1". Tests: two older checks expected nearest-share sizes (r107: 11 -> 10 and 35 -> 34 shares; r112: 22 -> 21), updated; 5 new checks. Tests: 506/506.

## r152 (2026-12-18)
Research data is kept growing (user: free sources only, never overwrite, warn before the disk runs out). New `data/research/collect.py` + `collect_lib.py` (not in git: data/): Yahoo hourly (+daily), 5-minute and NEW 1-minute SPY/QQQ/IWM bars are MERGED into the saved files (new bars added, old ones kept, symbols never dropped, splits re-scaled, every save re-read and checked for lost bars, previous file kept as .prev, nothing written under 20 GB free). `fetch_bars.py` / `fetch_5m.py` used to re-download and overwrite (bars older than Yahoo's window were lost); they now call the collector. Weekly Windows task 'TwoLayerTrader research data' runs it. `python -m trader` shows a 'Research data: WARNING' line when the disk is under 50 GB free, a collection failed, or none ran for 10+ days. Tests: 501/501.

## r151 (2026-12-18)
Self-tests: 5 min -> 40 s, and no live Yahoo calls. Several tests run a full trader tick; with no list loaders injected, the setups' 8:00 lists downloaded ~1,500 stocks from Yahoo on every tick (`gapdown.yahoo_ranges`, `selloff.yahoo_liquid`: 224 of 290 s), against the rule that self-tests never call live services. `run_all` now fakes both, and answers every other `yfinance.download` / `yf.screen` empty (30 such requests from older tests); a new check confirms the block. A `restart` timed out on the slow suite (12-18, the old trader kept running). No trading code changed. Tests: 497/497.

## Tests/docs (2026-12-18, no version change: no trading code changed)
Privacy: the real Robinhood account numbers in `trader/selftest.py` ("your real case" and order-argument checks) replaced with fakes 900000001 / 900000002; the masked label in the test and HANDOFF.md is now ****0001. Also removed from the whole git history (rewritten with git filter-repo). Tests: 496/496.

## Docs (2026-12-17, no version change: trading code untouched)
Repository made public. README: opening (two layers, article link, disclaimer, requirements); research data marked not public. SETUP_GIT.md: public. MIT LICENSE added. .gitignore: `.robinhood_*.json` pattern added (all Robinhood login files, not only the three named ones).

## r150 (2026-12-10)
User rule: sell-off picks only from stocks Robinhood trades 24 hours. The 12-10 picks rebuilt at 15:50 (CIEN, AMAT, WSC, LBRT, MTRN) included WSC, which Robinhood does not trade overnight; the user does not want positions that cannot be sold overnight. The 8:00 sell-off list now drops stocks whose `all_day_tradability` is not tradable (`selloff_list` reports `not_24h`); a stock whose eligibility was unknown is asked again before its buy and skipped if still not eligible (`selloff_skip`, the next pick is bought). Not a tested rule (no history of 24-hour eligibility). `broker.tradability` asks 20 symbols per call (the tool's limit; was 10). Tests: 496/496.

## r149 (2026-12-10)
Fix: the 12-10 sell-off signal (SPY -2.73% at 15:50) bought nothing and its picks were wrong. Four causes. (Corrected 2026-12-22: this build fixed the wrong picks, not the missed buys; with the same rate limit it still bought 0 of 5. Fixed in r155.)
(1) Robinhood's `get_equity_quotes` now adds a `not_found` field that its own output schema forbids; the MCP client rejected every quote batch holding an unknown symbol (`setup_error` "Invalid structured content"). The trader now reads replies without that strict schema check (`robinhood.lenient_results`; our parsers take only known fields).
(2) With batches rejected or throttled, the sell-off check ranked the "20 biggest losers" from the A-B stocks only (picks AMD, AMKR, ACMR, AMAT, ACLS instead of about CIEN, AMAT, STRL, WSC, LBRT). Now the sell-off and gap-down checks decide only with quotes for >= 90% of their list (`selloff_wait` / `gapdown_wait`, retried each loop; `selloff_missed` if never complete by 15:57); a failing batch no longer aborts the check.
(3) Every buy hit Robinhood's rate limit and the loop went on down the list (150 failed orders in 3 min, each stock backed off for an hour). A rate-limited buy now stops the loop (same pick next loop) and sets no backoff.
(4) At 15:55, right after the three gap-down sales, the account read $5,457 (sold positions gone, cash not yet credited, INTC adopted back from the lagging position list) vs $6,114 real: a false -7% account guard for the day. A guard breach now needs a second reading >= 60 s later (buys pause meanwhile, nothing latched), and a stock the trader sold in the last 10 minutes is not adopted.
No orders were filled by the failure (checked on Robinhood). Research (no rule change): sell-off pool 30 / 10 picks all worse than live (`so_pool_picks.out`: pool 30 x 5 -0.22%/signal, t -2.5); live rule on SPY <= -2.5% days +2.81%/signal (179 signals, `so_spy_deep.out`). Tests: 494/494.

## r148 (2026-12-09)
`shadowhold`: partial sales by hand were missing (user: 12-09 after-close sales of MXL x3, SITM, TTMI, and the 15:44 MXL share). Two causes: their records ("sold by hand (part)") had no setup field (`ekind`), and their id `SYM-<entry>-hand<sale>` was parsed for the entry time from the wrong end. Now the trader writes `ekind` on partial-sale records (learnmode), shadowhold reads the setup from the description for older ones, takes the entry time from the 2nd part of the id, and adds one shadow row per sale (keyed by trade id). Hand sales use the trader's own SPY level at purchase when it still holds the stock (was Yahoo's close, which split one batch into two lines); the 12-04 and 12-07 rows in shadow_hold.json were corrected to 728.35 / 720.745. Tests: 487/487.

## r147 (2026-12-09)
`shadowhold --verbose`: a position you sold whose as-if-kept copy is still running showed "open" in the Kept position column, which read as if it were still held (user). Now: "sold; as if kept until MM-DD" (the rule's sell date). Tests: 487/487.

## r146 (2026-12-09)
`shadowhold` fixes (user: batches missing in `--verbose`). (1) Setup positions the trader still holds were never listed (the whole 12-04 sell-off batch MXL/TTMI/COHR/MTSI/SITM, BE/SNDK of 12-07): now shown as open batches (By `open`, Now P&L, status/sell date), left out of the ALL total. (2) Positions sold by hand in the Robinhood app (12-09 PENG, MU: "closed outside the trader (sold by hand)") were listed as rule sales (Kept = Sold); now followed as if kept like `close` sales (added once to shadow_hold.json with the real sale price; SPY's close on the entry day stands in for the SPY level). Tests: 487/487.

## r145 (2026-12-08)
Fix: the r109 handover never fired on a Friday or the day before a market holiday. The weekend sale (15:50) ran before the sell-off check (also 15:50), so today's gap-down pick was already being sold when the sell-off setup looked at it. Now the setups run first, then the weekend sale sells what is left. On other days nothing changes. Re-test of the handover with the r137 picks (5 highest-beta of the 20 biggest losers; it was proven on the old 5-biggest-losers rule): 24 handovers in 3 years, +8.52% vs +5.23% for the stock bought instead over 5 days (+3.29, t 1.3, better on 14 of 24, both halves positive: +3.89/+2.69), 6 of them on Fridays (data/research/review/handover_r137.out). The handover is kept. The user's reverse idea (add to a held sell-off position instead of buying pick #4) tested unproven (+0.30%/day, t 0.3, `gd_add_so.out`). Tests: 485/485 (the early-close test now checks a handover before the weekend sale; it fails on r144).

## r144 (2026-12-07)
Fix: stock splits. SITM (sell-off pick 12-04, 1 share at $428.97) split 3-for-1 over the weekend; the trader logged it as "shares added by hand" (qty 3, entry $142.99: right) but kept its other stored prices pre-split (quote at the buy $428.08, high, stop), so the fill-cost record at the sale would have shown about -67%. A reverse split would have been taken for shares sold by hand. Now a quantity change with the same cost basis (within 1%) and a price change > 20% is a split: event `stock_split`, the stored prices are rescaled, no trade record; a position split before r144 (SITM) is repaired once. Sell-off exits were never affected (they use the entry, which was right). Tests: 485/485.

## r143 (2026-12-05)
Fix: the gap-down market check is decided once at the open. 12-04: SPY -0.72% at 9:30 -> signal (CLSK, MARA, COHR); CLSK bought on its 1% dip at 9:30; at 9:32 SPY had recovered to -0.49% and the re-check on every loop ended the day's buys, so MARA and COHR were never bought. The tested rule uses SPY's opening gap only; it is now fixed at the first look after 9:30 (as the picks and their 9:30 prices already were). Tests: 483/483.

## r142 (2026-12-03)
Robinhood login expiry handling (no rule changes). 12-03 15:31 ET the saved login (11-26, expires_in 579593 s) expired, refresh was refused, and every reconnect opened a browser login that timed out after 300 s while its listener kept running on port 8765; the user's logins went to stale attempts ("State parameter mismatch") and were lost until the 16:36 restart.
- One login listener at a time: a login waits at most 30 min (or until stopped), then closes its port; a new attempt closes the old one; no SO_REUSEADDR on Windows. A timed-out start-up login is abandoned cleanly.
- Reconnect logs in in the background: no second login or tab while one is pending (a new one only after 30 min); `login_needed` logged once with the URL; Robinhood calls fail at once (`LoggedOut`) meanwhile, the loop logs that every 5 min only.
- Expiry: `saved_at` stored with the tokens; `python -m trader` shows "Robinhood login expires ..."; `login_expiring` logged (and printed) 24 h and 2 h before and when it falls inside the next regular session.
- `positions_unmanaged` every 15 min with the symbols while logged out with positions. `claude_login_failed` once a day when Claude Code fails on an auth error and the API backup is used (its expiry cannot be read).
Tests: 482/482.

## r141 (2026-12-03)
Fix: a setup buy that never filled. 12-03 gap-down: COIN's dip order (limit $95.70 at the ask, 9:30:09) never filled because the price bounced; the gap-down loop counted it as bought, so no cut-off buy followed; at 9:40 the trader dropped it as a "closed" trade (P&L 0, fake fill cost -2.5%) and its order stayed open at Robinhood. Now: (1) a gap-down dip order still unfilled at the 9:35 cut-off is cancelled and the pick bought at the cut-off price, as the rule says; the gap-down window stays open while one is pending; (2) any buy not filled after 10 minutes is cancelled at the broker and dropped without a trade record (event `buy_unfilled`). Tests: 472/472.

## r140 (2026-11-25)
Fix: the 1-minute research collector (r120, `m1collect.py`) never saved a live day: the broker returned bars without their timestamps, so every run failed ("too many values to unpack", 11-24 and 11-25 lost). `historicals(..., with_ts=True)` now returns (time, bar) rows and the collector asks for them; the self-test now goes through a broker-shaped fake. Tests: 470/470.

## r139 (2026-11-25)
(User) Rally record `python -m trader rallies` (`rallies.py`): every SPY +3% day since 2008 with SPY after 1/5/10 days and a result (held / faded / erased = back to the pre-rally close within 10 days), its driver and macro yes/no (`rallies note`), and why it held or faded. The trader adds new rallies once a day at 16:20 ET with that day's Yahoo SPY headlines (event `rally_day`). Seeded drivers: 11-23 (NVIDIA CEO, not macro, user's reason for the fade) and 5 known macro rallies. History so far: 61 rallies, SPY 5 days later -2.2% on average. Research only, no trading change. Tests: 469/469.

## r138 (2026-11-25)
`shadowhold`: batches the trader closed by its own rule (rebuilt from learn_trades.jsonl each run) now show the beta at purchase too; computed once (Yahoo) and cached in shadow_hold.json under `rule_betas`. Tests: 465/465.

## r137 (2026-11-25)
(User decision, an exception to the t >= 2 rule) Sell-off setup: (1) picks = the 5 highest-beta (60-day beta vs SPY) of the 20 biggest liquid losers, instead of the 5 biggest losers (pooled 224 signals +0.58%/signal, t 1.4, both sets positive). Betas for the whole liquid list are loaded at the 8:00 list step (Yahoo, chunks of 400); at 15:50 Robinhood is tried once if they are missing; without betas the order is the old one. (2) Every sell-off position is sold at the close (>= 15:50) on a day SPY is up >= 3% vs the previous close, from day 1 (+0.53%/signal, t 1.6, both halves positive; selling on +1..2% days lost, t -1.6..-2.2). Not built: taking the profit at the first sign of weakness (first down close in profit -0.69%, t -3.1; in profit and SPY red -1.02%, t -3.3; `user_beta_tp.out`). Tests: 464/464.

## r136 (2026-11-25)
(User) `shadowhold` lists every closed setup batch: besides the ones you sold (followed as if kept), the batches the trader closed by its own rule, read from learn_trades.jsonl (By = rule, Kept = Sold). New column By (you / rule). Tests: 461/461.

## r135 (2026-11-25)
`shadowhold` reads sale prices of manual closes again: the journal filter looked for '"closed by you"' with quotes, but the record says 'closed by you (python -m trader close)', so new sales showed Sold $0. Today's 3 gap-down positions (CLSK, COHR, MARA, sold 10:04 ET before r134 existed) were added to the shadow hold by hand. Tests: 460/460.

## r134 (2026-11-25)
(User) `shadowhold` also follows gap-down positions sold by hand with `close`: as if kept to the rule's 15:55 sale that day (the day's close stands in; -10% emergency stop on the day's low, which may precede the entry). Batches are per entry date and setup (`11-25 GD`, `11-16 SO`). The r109 handover (a gap-down pick among the 5 biggest losers at 15:50 becomes a sell-off position) is not replayed. Tests: 459/459.

## r133 (2026-11-25)
The r132 60-second re-price of unfilled regular sells follows the close clock: 12:54-13:00 ET on an early close (11-27), not 15:54-16:00. Tests: 458/458.

## r132 (2026-11-24)
Sell orders in regular hours: limit 0.3% under min(bid, price) instead of at the cached bid (still fills at the best bid; a stale bid can no longer leave the order above the market), and an unfilled regular sell between 15:54 and 16:00 ET is cancelled and re-priced after 60 s instead of 5 min. Why: 11-24 the MARA gap-down exit at 15:55 was sent at 5.47 (bid from a stale quote) while MARA traded 5.40-5.46; it sat 5 min and was resold after hours at 5.41 (about -$3.60). Extended-hours sells unchanged. Tests: 458/458.

## r131 (2026-11-24)
(User) `shadowhold --verbose`: a Beta column and a beta mark next to high-beta stocks (beta >= 1.5 vs SPY, 60 daily returns before the purchase date; the research cut, unproven). Stored once per position in shadow_hold.json (Yahoo bars; positions copied by `close` keep the trader's own beta when it has one). Tests: 457/457.

## r130 (2026-11-24)
(User) `shadowhold` uses Yahoo only (closes and the current price, 5-minute bars incl. pre/after hours). It no longer opens its own Robinhood session, so it can never refresh or prompt the login the live trader shares (risk of a stuck login like 11-23). The `selloff_beta` record keeps Robinhood daily bars (inside the trader's own session). Tests: 456/456.

## r129 (2026-11-23)
(User) `shadowhold` default view: one line per batch (SPY level, stocks, day, sell date, Sold $ / Kept $ / Now $ / Diff) and a total; `shadowhold --verbose`: per batch a status sentence (e.g. "day 4 of 5: sells at the close on Tue 11-24 if SPY closes >= 732.44, otherwise holds to day 10 (Wed 12-02)") and a readable row per stock. Data (user): closes are static, they come from Yahoo daily bars (5-minute fill when the daily bar lags); Robinhood gives only the current price of each stock (latest trade incl. pre/after hours) when `shadowhold` runs. The `selloff_beta` record keeps Robinhood daily bars (r128). Tests: 456/456.

## r128 (2026-11-23)
(User: why Yahoo instead of Robinhood?) Robinhood first, Yahoo only as fallback: `shadowhold` reads split-adjusted regular-hours daily bars (`RobinhoodBroker.daily_bars`, new) and the latest trade incl. pre/after hours from the raw quote, over a read-only session like `mag7`; the `selloff_beta` record (r126) takes its betas from Robinhood daily bars over the trader's own connection (`source` field). Robinhood publishes the day bar late (11-23 evening an interpolated placeholder): missing recent days are rebuilt from regular-hours 5-minute bars (only the missing days, 5 symbols per call, under the 1 MB answer limit). The liquidity list stays on Yahoo (1,500 stocks in one download). Tests: 457/457 (2 new).

## r127 (2026-11-23)
(User) `shadowhold` table made compact (78 columns): one header line per batch with its SPY level, per stock entry / sold / kept price, day ("4/5", "5/10") and sell date, Sold$ / Kept$ / Now$ / Diff; batch subtotal and total. Fix: Yahoo daily bars lagged (11-23 evening: today and SNDK's 11-20 missing, so marks fell back to 11-20); missing days of the last 5 are rebuilt from regular-hours 5-minute bars. Tests: 455/455.

## r126 (2026-11-23)
(User) Research record, no trading change: after the sell-off buys (15:50) the trader logs `selloff_beta`: for the day's top 20 losers the % move, 60-day beta vs SPY and own-news part (move - beta x SPY move), plus the 5 highest-beta of the 20 (the unproven alternative from `beta_pick.out`) and their prices; the bought positions get `beta` / `own_pct`. Yahoo daily bars, after the orders, any error only skips the record (`selloff_beta_error`). `shadowhold` is now a table (per stock: entry, sold at, kept, now, status such as "day 4 of 5, sells 11-24" or "day 5: sells today if SPY >= x, else day 10"; subtotal per batch; total; Kept-Sold column), and exits are taken only on completed days (before 16:15 ET today's bar only marks the price). Tests: 455/455 (5 new).

## r125 (2026-11-23)
(User) `shadowhold` also shows a "now" value per open position, batch and total: the latest price incl. premarket/after hours (Yahoo 5-minute bars, about 15 min late) with its time. Reference only; the shadow exit rule still uses regular-hours closes. Tests: 451/451 (1 new).

## r124 (2026-11-23)
Self-test fix: "your real records were not touched" also excuses the running trader's own files (data/live, data/paper, data/levels) when its heartbeat is stale but it still holds `run.lock` (e.g. stuck in a Robinhood login retry). On 11-23 the stuck r122 trader made the r123 restart fail that check. Its 17:00 ET levels update (data/levels) is excused too. Restart lesson: a trader stuck in the 5-minute login wait does not see `stop`; end it with `taskkill /PID <pid> /F` (only with no open orders), then `start`. Tests: 450/450.

## r123 (2026-11-23)
(User) Shadow hold: sell-off positions sold by hand with `python -m trader close` are followed as if they had been kept, under the live sell-off exit (-20% stop; day-5 close, or day 10 when SPY is still below its entry level), on daily Yahoo bars (closes stand in for the 15:50 price). `close` copies open sell-off positions to `data/live/shadow_hold.json`; the sold prices come from the journal. New command `python -m trader shadowhold`: per batch (entry date) shadow P&L vs what the sale got; finished exits are stored. Seeded with the 20 positions the user sold on 11-23 (sold +$107.10; at the 11-23 close holding was about $100 worse). Research only, no trading change. Tests: 455 (6 new; the "real records not touched" check fails while the live trader writes its log).

## r122 (2026-11-20)
(User) While sell-off positions are open, the pick size never grows: it is locked at the slot (1/23 of the account) of the first pick of that sell-off episode, so a deposit or a gain does not raise it; a falling account still lowers it. The lock (`state["slot_lock"]`) clears once no sell-off position is open. Applies to every setup pick in that time. Tests: 444/444 (1 new).

## r121 (2026-11-20)
Sell-off positions are held to day 10 instead of 5 when SPY is still below its price at the entry on day 5 (the sell-off went on). 3 years, 68 signals: +3.58%/signal vs +2.87% (paired t=2.0, both halves better; `data/research/review/hold_streak.out`). SPY at the buy is stored on the position (`spy_entry`); positions bought before r121 use that day's SPY close (Yahoo). Unknown SPY -> sold on day 5 as before. Tests: 443/443 (2 new).

## r120 (2026-11-20)
After each gap-down signal day the trader saves the day's Robinhood 1-minute bars (9:30-16:00, top 10 candidates) to `data/research/review/rh1m_gd.json` and the day to `rh_days.json` (`trader/m1collect.py`, after 17:00 ET, event `m1_saved`). Robinhood keeps 1-minute bars only about a month; the scale-in entry tests (user ideas, 11-19) need more signal days. Research only, no trading change. Tests: 441/441 (2 new).

## r119 (2026-11-17)
`close` (user): only sells; the strategies carry on as usual (no buy block for the rest of the day). The request is never saved: if the trader is not running, nothing happens (it says so), and a leftover `CLOSE_ALL` is deleted at startup. Tests: 439/439.

## r118 (2026-11-17)
`python -m trader close` (user): sells every position at once. Asks you to type CLOSE (or `--yes`), writes `CLOSE_ALL`; the running trader sells everything it tracks plus anything else in the account at the bid (protective sell, any session), logs `CLOSE_ALL` / `close_all_done`, then makes no setup buys for the rest of that day. If the trader is not running, it sells on its next start (delete `CLOSE_ALL` to cancel). Tests: 439/439 (1 new).

## r117 (2026-11-17)
Level statistics, research only (user): `trader/levels.py`, `python -m trader stats` (`stats rebuild` rebuilds the baseline; `stats <level>` shows one level). For VWAP, 20/50/150/200-day SMA, 20-day volume-profile POC / nearest HVN / LVN, swing support/resistance and the prior day's high/low: how often a touch holds, breaks or flips within 5 days (VWAP: 2 h), and how far price overshoots on touches that held (median / 90th percentile, ATR and %), by volatility group (ATR% <2 / 2-4 / >4). Controls: a random price at the same distances (daily) and a random intraday level (VWAP), so a level only counts if it beats chance. 150 stocks, hindsight-free (50 per volatility group, chosen on the first 60 days of data, $20M/day). Baseline from data/research (daily 3y, hourly 2y, 5-min 60d): 253,297 touches. The trader adds new resolved touches every weekday after 17:00 ET (Yahoo; event `levels_update`) and appends a snapshot so `stats` shows how the numbers move. First result: no daily level holds more often than the random price (all within -2..+2 points; ~38% held, ~37% broke, ~25% flip); VWAP +1.7 points vs its control (+3.9 on volatile stocks). Overshoot on holds: median 0.27 ATR, 90th percentile ~0.75 ATR at every level (volatile stocks ~1.4% / 4%). Tests: 438/438 (3 new).

## r116 (2026-11-17)
Momentum research removed (user). While the tested setups trade: no 15-stock momentum list at startup (`start`/`restart` step 4 dropped, `run` keeps no stock list), no shadow trades (`_shadow_step`/`_shadow_scan`) and no day-type updates (`_market`). Why: 902 shadow trades (11-10..11-17) lost under every one of 20 exits (best -0.26%/trade, live rule -0.38%), getting worse by day; 15 evolution rounds, none adopted. The paused momentum mode keeps its code. Tests: 435/435.

## r115 (2026-11-17)
Startup output cleanup (user): playbook mode no longer prints the paused momentum strategy's settings (risk per trade, R-based management, old 1%/4% account guards, hard ceilings, planner, Claude budget/token pool, "SETUPS (r101)"). The feed header now shows the account, the two live setups, the stops, the r114 crash breakers and the shadow list (research only, never bought). `restart` prints the shadow list on one line instead of per-stock checks, the live setups from `setups.LABEL`, and the trader's real process id (not the venv launcher's). Strategy mode keeps its old header. Tests: 435/435 (1 new).

## r114 (2026-11-17)
From the outside review (user: items 1, 2, 3, 4, 7, 8, in order).
1. Account crash breakers for setup buys (`LearnTrader._guard_ok`, `data/live/guard.json`, events `ACCOUNT_GUARD`, `buy_blocked`): no new setup buys for the rest of the day once the trading account (without manual positions) is 7% under the day's start; none once 15% under its peak, until `python -m trader resume` (the peak then restarts). Stops and exits keep working; the status shows when a guard is on. Why these levels (data/research/review/pf_guard.out, 2 years, both setups, $4,975 at 1/23): worst day -6.2%, worst drawdown -6.2%; every guard tight enough to fire on history only blocked profitable buys (-2% a day: -$1,141; 5% under the peak: stuck, -$3,845), so the breakers sit just outside the tested range - insurance against a crash the data does not contain, at no cost on history.
3. Fill cost log: each setup position records the quote its buy was decided on and the price the backtest assumed (gap-down: the 9:30 print; sell-off: the 15:50 quote) and the quote its sell was decided on; each closed trade gets `fill` (entry vs quote, entry vs backtest, exit vs quote, total vs backtest, %) and an event `fill_cost`; the status shows the average per setup.
Tested, no change (t < 2 vs live on the same signal days): 2. skipping earnings drops (picks on an earnings day +0.87% vs +3.89% without, but replacing them with the next-ranked stock: -0.34%, t=-0.9; volume-spike proxies -0.2..+0.1%); 4. sell-off liquidity floor $50M/$100M/$200M: -0.06/-0.24/+0.25% (t<0.6); 8. gap-down SPY trigger -0.6/-0.75/-1.0%: the skipped days still earned -0.50/+0.59/+1.18% (total +149/+124/+80% vs +143% live; -0.6% gains +6% on 12 days, t=-0.4). 7. Per-year check of tuned rules: r103 gap -3% vs -2% -0.38/+0.35/+0.64% in 2024/25/26 (unstable, stays unproven); r104 -20% stop vs none +0.02/-0.10/+0.04% (insurance only).
Tests: 434/434 (3 new).

## r113 (2026-11-17)
Fix: `python -m trader restart` crashed with `PermissionError ... heartbeat.json` when it read the heartbeat at the moment the running trader was replacing it (Windows locks the file for an instant). The read now counts as "no report yet" and is retried a second later.

## r112 (2026-11-17)
Pick size ignores manual/transferred positions: the 1/23 slot is taken from the account minus the value of `manual` positions, so transferring a holding in does not make every setup pick bigger while the cash stays the same (which would have cut or skipped picks for cash). Setup results stay separate: manual trades are recorded with `ekind: manual` and are not counted in the per-setup results.
Tests: 431/431.

## r111 (2026-11-17)
Manual and transferred positions (user): shares in the account the trader did not buy (bought by hand, or transferred in from another account) are adopted as `ekind: manual`: kept until the user sells them, sold only if the price falls 20% under the current average cost (the sell-off setup's stop, `setups.MANUAL`), checked in regular hours only, held overnight and over weekends (no Friday close), never sold to make room. Before r111 they got the old r68 intraday exits (trailing stops, Friday close), which could sell a transferred long-term holding within minutes. Shares added by hand to any held position (r90) keep one position: quantity and average cost follow Robinhood and the stop moves with the new average; `position_changed` now logs the new stop.
Tests: 430/430 (4 new).

## r110 (2026-11-16)
Gap-down entry (user's choice): the 3 picks and their prices are fixed at the first look after 9:30; each is bought as soon as it trades 1% under that price, or at 9:35, whichever comes first (`gapdown.DIP_PCT`, `BUY_AT_HM`, `entry_due`; retries until 9:38). Before: bought at once at 9:30. The reason for each buy ("bought on a -1.2% dip" / "bought at the 9:35 cut-off") is in the position's text; `gapdown_signal` logs the rule.
Why (data/research/review/drop_or_time.out, first5_rh.out): best cell of the drop x time grid in both data sets. 15 days of real 1-minute bars: +0.50..0.59%/day for the 3 picks against the 9:30 buy (t=3.4..4.2, 12-13 of 15 days); cut-offs 9:33-9:37 within 0.1% of each other. 27 signal days of 5-minute bars: +0.19%/day (t=1.1, both halves +). Unproven on signal days alone (t < 2): adopted on the user's decision, to be re-tested as signal days accumulate.
Tests: 426/426.

## r109 (2026-11-16)
Handover (user's idea): when the sell-off setup triggers at 15:50 and one of the day's 5 biggest losers is a stock the gap-down setup bought that morning, the position is handed over to the sell-off setup (kept 5 trading days from now, -20% stop from its real entry, counts as one of the 5 picks; event `handover`) instead of being skipped and sold at 15:55. Other gap-down picks are still sold at 15:55.
Why (data/research/review/handover.out): on days both setups triggered (37 of 83 gap-down days) this happened on 11 days, 12 picks: the handed-over stock made +11.24% over the next 5 days against +1.55% for the 6th-ranked stock live bought instead (difference +9.69% per pick, t=3.2, better on 11 of 12). Keeping ALL gap-down picks 5 days was worse than the sell-off's own picks (+2.14% vs +3.53%, worst -25%), so only top-5 losers are handed over. Small sample (12 picks), but it passes the paired t >= 2 rule.

## r108 (2026-11-16)
Making room for a new signal (user's rule): when a setup pick would be cut or skipped for cash, the trader first sells sell-off positions that are on their 4th trading day and in profit, the largest profit first, until the pick fits (`_make_room`, event `room_made`); if the cash has not arrived yet, the setup's buys wait up to 20 s and continue on the next loop in rank order. Never sold for this: positions at a loss, positions younger than day 4, gap-down positions. A stock sold this way is not bought back for 30 min. Regular hours only.
Why (data/research/review/swap_rule.out, day5_odds.out, hold_losers.out): a day-4 winner earns 0.00% on its last day on average (+0.86% on new-signal days) against +3.44% over 5 days for the new picks: swap gain +2.63% per day (t=0.8, 7 of 10 days; with SPY <= -1.5%: +6.31%, t=2.0). Day-4 losers still gain +0.82% (60% of cases) and day-3 positions +2-5%, so they are left alone. Unproven overall (t < 2): built on the user's decision that a missed signal costs more; at 1/23 sizing it would not have fired once in the 2-year replay (it matters in a sell-off lasting most of a week).

## r107 (2026-11-16)
Equal dollars per pick (user): every pick of every setup gets 1/23 of the account (`setups.SLOTS`, config `management.setup_slots`; about $216 on $4,975) in whole shares, at least 1 share, so a higher-ranked pick is never dropped for its price. Cash and the account ceilings cut an order to what fits instead of skipping the pick (skipped only when not even 1 share fits). A setup buy that fills only in part keeps the filled shares and cancels the rest (`buy_partial`). `setups.MAX_OPEN` records the most picks each setup holds at once (gap-down 3, sell-off 15); a self-test checks they fit in the slots. Positions opened before r107 keep their size.
Why: the backtests weight picks equally while live bought 1 share each (a $545 share counted 37x a $15 one); the account was raised to $4,975. Replay of both setups at $4,975 (2 years, data/research/review/size_now.out): 1/23 -> all 587 picks bought, at most 70% invested, +$4,693, worst drawdown -$450 (-9%); 1 share +$2,042 / -$391; 1/18 +$5,945 / -$623 with 88% invested. Upper bounds (today's index members only, no crash in the sample). When a strategy is added: add its MAX_OPEN and choose SLOTS again with size_now.py.

## r106 (2026-11-16)
Setup picks are always `setups.SHARES` (1) share each. Before, setup buys used the momentum-era size rule (`shares_per_position`: all closed trades + the momentum shadow average), which could have raised them to 5 shares on results unrelated to the setups. Self-test for account limits no longer reads the user's config.yaml percentages.
Full review of both setups (data/research/review/: gd_hourly.py, m5_replay.py, so_daily.py + .out). No rule change (nothing reached a paired t >= 2). Findings:
- Gap-down (2 years hourly, 85 days): +1.68%/day, t=2.8, 95% CI +0.5..+2.9%, every year positive; data sanity fine (20 of 248 picks with a first print > 1% from the official open, none decisive). Holds for stocks >= $20M/day (+1.51%), entry cost up to 0.4% (+1.38%), 1 share per pick (+1.46%, t=2.3). Weak points: 5 best days carry almost half (without them +0.92%); the whole edge is in the first hour (open -> 10:30 +1.03%; buying at 10:30 +0.42%, t=1.0; 5-min: by 9:35 +0.46% is gone); SPY gap -0.5..-1.0% alone is +1.18% (t=1.6), <= -1% +2.50% (t=2.5); last 60 days (5-min, 8 signals) -0.72%/day (one -8% day; median +0.36%). Live 11-16 fills were within -0.3..+0.2% of the official open.
- Sell-off (3 years daily, 70 signals): +2.98%/signal, t=3.5, every year positive, strong in every liquidity tier incl. >= $500M/day (+2.88%), so survivorship is not the main driver; 15:50 vs close prices differ by +0.06% (5-min, 5 signals). Weak points: signals cluster, first day of each bunch only: +2.07%, t=1.8 (28 independent cases); sample is a rising market without a crash; last 5 signals (5-min) ~0%.
- Sizing mismatch: backtests weight picks equally, live buys 1 share each (a $545 share counts 37x a $15 one). 1-share results: gap-down +1.46%, sell-off +4.01% (luck of expensive winners, not an edge). Cash-limited 1-share simulation of both setups over 2 years on $1,990: +$1,954 (gap-down +$248, sell-off +$1,707), worst drawdown -$339; survivorship and the clustering above make this an upper bound.

## r105 (2026-11-16)
Hard ceilings now apply to setup buys: a share above the max position (limits.max_position_usd, 25% of the account) is skipped for the setup's next pick, and no buy may take open exposure (all account positions + unfilled buys, at the latest price) above max total (limits.max_total_usd, 50%); event `buy_skipped_cap`. No Claude explanation/lesson for setup trades any more. CLAUDE.md: live rules change only with a paired t >= 2 vs the current rule.
Why: on 11-16 the startup banner showed $199 / $497 / $995 ceilings but setup buys only checked cash: exposure reached ~$1,190 (60% of the account) at 15:50 and one LITE share was 27% of it. Claude's explanations of setup trades used the momentum-era framing ("no entry context recorded") and wrote misleading lessons. r103/r104 were each +0.26% (paired t=1.1 for r103): kept (neutral at worst, plateau, both halves) but marked unproven.

## r104 (2026-11-16)
Sell-off reversal: stop widened from -15% to -20%.
Why: 3-year replay (data/research/sopicks.py, daily lows, 69 signal days): no stop +2.68%/signal, -20% +2.70% (worst day -11.6%), -15% +2.44% (worst -13.2%), -10% +2.00%, -7% +1.31%: these losers often dip further before the bounce, so a tighter stop sells near the low. Pick-rule variants tested after the first live signal (11-16: BBWI, ADEA, DOCN, LITE, CIEN; drops verified against Robinhood closes) and rejected, all below the live rule's +2.68%: diversify by 60-day correlation (+2.13..+2.65%), drop scaled by volatility (+1.01%), skip news crashes worse than -12/-15/-20% (+1.76/+1.69/+2.53%), normal-volume only (+2.22%), high-volume only (+1.35%), skip stocks already down 10% in 5 days (+2.67%), 10 picks (+2.37%).

## r103 (2026-11-16)
Gap-down setup: a stock must gap <= -3% (was -2%) to qualify.
Why: hindsight-free S&P 1500 replay (data/research/daytest.py data, 2 years hourly): 85 days +1.68%/day (median +1.32%, 62% winning days, t=2.8, halves +1.57/+1.78) vs +1.37% (t=2.3) at -2%; every threshold from -2.5% to -4% beats -2% in both halves, so -3% is the middle of a plateau, not a single best point. Prompted by the first live signal (11-16: MXL +1.27%, CLSK +0.48%, MRNA -1.83% with only a -2.5% gap; MRNA's own record on such days is -0.41% over 34 days) but decided on the 85-day replay. Tried and rejected: skipping stocks with a negative past record of their own (+1.58% or +1.00% depending on the definition: not robust).

## r102 (2026-11-15)
Exchange calendar (`common.py`: NYSE holidays and 13:00 early closes for 2026-2027, `trading_day`, `close_hm`, `close_clock`). No session on a holiday (nor the overnight session leading into one); on an early close regular hours end 13:00 and after hours run 13:00-17:00. Close-relative rules move with the close: gap-down sell 12:55, sell-off buys 12:50-12:57 and sells 12:50, Friday no-buy/flatten 3 hours earlier. The weekend rule now applies on the last trading day before any break (e.g. Wed 11-25 before Thanksgiving, Thu 12-24). Sell-off hold counts trading days (holidays skipped, as in the backtest). Shadow trades and the day-type reader use the calendar for "regular hours now".
Why: before, the trader had no calendar; on Fri 11-27 and Thu 12-24 (13:00 close) the gap-down 15:55 sell and the sell-off 15:50 buy would have run after the close (after-hours buys break the regular-hours-only rule; a day trade could stay open over the weekend). A self-test fails when the calendar ends within 60 days.

## r101 (2026-11-13)
Several live setups side by side (`trader/setups.py` registry; config `management.setups`, default `[gapdown, selloff]`; each position tagged with its setup's `ekind` and exited by that setup's rule; closed trades record `ekind`; status shows results per setup). New setup **sell-off reversal** (`trader/selloff.py`): when SPY is down <= -1% vs the previous close at 15:50, buy the 5 liquid S&P 1500 stocks (20-day avg $ volume >= $20M, price >= $5; list built from 8:00) with the biggest drop on the day at 15:50-15:57, hold 5 trading days, sell near the close; -15% stop; exits only in regular hours; kept over weekends (Friday flatten skips multi-day setups, and the Friday no-buy window does not block entries at the close). A stock held by one setup is skipped by the other (next pick); a buy the cash cannot cover is skipped and logged. Both setups at 1 share.
Why: 3 years of daily bars, S&P 1500, per signal day after 0.2% costs (data/research/edges.py, edges2.py): SPY <= -1%: 69 days +2.68%/signal (t=3.1), both halves and every year positive, +2.0% vs all liquid stocks; -1.5%: +4.1%; -2%: +5.3%; large caps only +3.3%; first day of each sell-off only (20 episodes) +2.75% (t=1.9). Tried and rejected the same day: liquidity-grab bounce after a straight-down first 5 minutes (9 months of Robinhood 5-min bars, SPY/QQQ/TSLA/COIN/MSTR: negative), early-drop longs and shorts, weekly losers (weak once overlap removed), momentum, 52-week highs, overnight holds. Caveats: survivorship (strongest for losers), no crash in the sample.

## r100 (2026-11-12)
The S&P 1500 member list used by the gap-down setup is refreshed once a day after 16:30 from Wikipedia (S&P 500/400/600 pages; free, a few seconds, no Claude) into data/sp1500.json; a read with fewer than 1,400 symbols or an error keeps the previous list (event `gapdown_pool`: added/dropped). The shipped trader/sp1500.json is the fallback. Status/start text now describes the gap-down setup instead of momentum learning.

## r99 (2026-11-12)
New and only entry (user decision after the research below): the **market gap-down setup** (`trader/gapdown.py`). From 8:00 the trader builds the day's list of volatile S&P 1500 stocks (20-day average range >= 4%, `trader/sp1500.json`, Yahoo daily bars, top 200). At 9:30-9:35, if SPY opens <= -0.5% vs the previous close, it buys the 3 most volatile stocks that gapped down <= -2% (spread <= 0.6%) and sells them at 15:55; only an emergency stop at -10%. No buys in premarket, after hours or overnight, and no momentum entries (`management.entry_mode: playbook` restores r98's entries). Shadow learning and the old exits for positions already open continue.
Why: a replay of r98's live rules on 60 days of bars lost before costs (-0.10%/trade, 2,117 trades; after costs -0.23%), slower exits too (-0.31%), as did gap-down reversals, gap-and-go on a hindsight-free list and 15 first-3-hour setups (1,527 stocks, 2 years). The market gap-down setup counted per day (S&P 1500 only, 2 years of hourly bars): 86 days, +1.37%/day after costs, median +1.03%, 59% winning days, t=2.3, both halves positive; SPY on the same days -0.03%; volatile stocks that did not gap down +0.30%. Entry timing (60 days of 5-min bars): 9:40+ entries 0.4-1.3% worse than 9:30-9:35. Caveats: survivorship (today's index members), many variants tried, single days to -13%, and the last 2 months were negative (5 signal days -2.6%/day).

## r98 (2026-11-12)
Cautious days, regular hours: open patient/fast trades (e.g. bought before r95, or before the day turned) move to the `tight` ladder at once, keeping their best price (CSCO: best +0.57% -> stop +0.4%). The 2-min check counts as passed and the 30-min limit runs from the switch (`policy_at`), also for day-type switches, so a switched trade isn't sold on time alone.

## r97 (2026-11-12)
Cautious-day `tight` exit (user): stop -0.1% from the start (was -0.3%); the stop climbs in 0.1% steps one step under the best gain: best +0.1% -> break-even, +0.2% -> +0.1%, +0.3% -> +0.2% ... until stopped out (replaces break-even at +0.2% and the 0.25% trail). Still out if not up after 2 min, 30 min max. Note: -0.1% is near the spread on many stocks; expect more stop-outs and re-entries.

## r96 (2026-11-12)
Cautious days: a re-entry after a losing exit that is >= 0.5% under the last exit (r95 reversal re-entry) skips the 2-buys-per-15-min pacing; it replaces a position just closed, not a new bet (`pick.lower_reentry`, event `pace_skipped`). NVDA 11-12: stopped 10:06, back under $159.98 at 10:08-10:11, then +2% to 10:17, while pacing blocked buys until 10:17. Other buys still wait.

## r95 (2026-11-12)
Cautious days (user rule): risk-off opens, down and neutral day types, or a risk-off macro reading. Regular-hours longs always use the new `tight` exit (no self-tuning override): stop -0.3% from the first minute; not up after 2 min -> out ("no instant direction"); best >= +0.2% -> stop to break-even (+0.02%); best >= +0.4% -> trail 0.25% under the best; out after 30 min at most. Open patient/fast trades switch to tight when the day turns down or neutral. After a losing exit, a cautious-day re-entry needs the price >= 0.5% under the last exit and momentum back on (reversal); no new-high rule, not limited to once a day. Shadows score `tight` for every signal so it can be compared.

## r94 (2026-11-12)
Trade more at 10:00-11:30 (user request). On up/neutral days in regular hours, 10:00-11:30 watches up to 10 candidates (was 5) and rescans every 30 s when none qualifies (was 60 s); event `morning_boost`. Entry rules, exits and the 15-position limit are unchanged; down/risk-off days unchanged (11-10 morning: 13 trades -$8.55). Evidence is mixed (morning live: 11-09 -$2.88, 11-10 -$8.55, 11-11 +$15.25; shadow hold 120m +0.72%/trade, n=20) - recheck by day type.

## r93 (2026-11-12)
Premarket (user: build r93). Evidence is thin (shadow: 11-11 only, 31 signals; live: 2 mornings), so each rule is logged and checked against tracked signals. (1) New exit `pm_hold` is the default for premarket momentum entries: -1% stop + profit lock until 10:00, then judged like patient (cut <= -0.5%, trail 1%). Shadow 11-11: hold-to-open +0.48%/trade vs fast_ext -0.27% (correction to r91, which said premarket shadows favoured fast_ext: they only beat the 15-60 min holds). Premarket is its own self-tuning context. (2) Entry filter as overnight (volume < 1.5x, < 1.5 ATR above VWAP) with a 0.3% spread cap (`premarket_entry_filter`). (3) 4:00-8:00: at most 2 positions opened in premarket (`premarket_cap`). (4) No second try after a losing exit this cycle. (5) Gap starters from 9:00 when the 9:00-9:29 macro reading is >= +0.6 (else 9:20); a reading <= -0.5 caps premarket positions at 1. Shadow `info.on_filter` now also tags premarket signals.

## r92 (2026-11-12)
Overnight entries (user: build r92). Overnight shadow (101 signals, 11-10/11-11): entries with a spread >= 0.15% (-0.15%/trade), a volume spike >= 1.5x (-0.25%, 7% won) or >= 1.5 ATR above VWAP (-0.12%) lost; the three filters together held 60 min made +0.18%/+0.30% per trade on both nights (n=11 each). Entries while the overnight score was <= -0.3 lost -0.30%; 49 of 90 live overnight trades were repeats. Now 8 pm-4 am: (1) entries need spread < 0.15%, volume < 1.5x and < 1.5 ATR above VWAP (`overnight_entry_filter` logs skips); (2) score <= -0.3: at most 1 position opened overnight at a time (`overnight_riskoff_cap`; earlier positions don't count); (3) no second try in a stock after a losing exit this cycle (after a winning exit it may return). Shadows still record every signal with `info.on_filter` (pass / reason) so the filter is checked against what it skips.

## r91 (2026-11-12)
Overnight exits (user: analyse all overnight trades). Live overnight: 90 trades -$5.56, 11% won, 61 held under 10 min; losses about the spread. Overnight shadow (100 signals, 2 nights): fast_ext, the live exit, was the worst rule on both nights (-0.18%/trade) while 60-min holds lost -0.05..-0.08%. New policy `ext_slow` (judge after 60 min, -0.6% stop meanwhile, then sell a loser or trail 0.5%) is the default for defensive trades 8 pm-4 am; overnight is its own self-tuning context (tuned on overnight shadows only) and every shadow now scores ext_slow. Premarket/after hours keep fast_ext (their shadows favour it).

## r90 (2026-11-11)
Positions changed by hand (user question). Before: added shares were ignored (the trader kept its own quantity and entry and sold only its share; the rest became a separate "adopted" position), a partial sale by hand left the old quantity, and a position closed by hand was recorded at $0. Now every loop the quantity and average cost follow Robinhood: added shares join the managed position (exits sell everything; stops/profit locks use the new average), a partial sale by hand is recorded at its real fill price, and a full close by hand is recorded at its real sale price (Robinhood's last filled sell).

## r89 (2026-11-11)
`python -m trader macro` is session-aware (user: "show me what I need to see; the right indicators at the right time"). It picks the phase (overnight, premarket, opening, regular, after hours) and shows a one-line verdict, only the inputs that matter then (e.g. no frozen VIX or credit at night, no Asia at noon, the opening rule at 9:30), big MAG7 movers, and what the trader is doing about it. `macro --all` keeps the full output. Stale-quote warnings are no longer printed for macro/overnight readings (stale inputs are already left out and named).

## r88 (2026-11-11)
Overnight score gets live inputs (user request). Robinhood ETFs checked live at 21:20: VIXY, GLD, TLT, EWJ, EWY, FXI quote fresh overnight (UUP/FXY don't: 5 h old, 17%/1.5% wide). Added as live votes (VIXY = volatility, GLD = gold fear, TLT = flight to safety / yield spike, EWJ/EWY/FXI = Asia), VGK from 03:00 ET. Every live ETF needs a bid/ask, a quote <= 10 min old and a spread <= 0.5% (VIXY <= 1.2%), else it is left out and named. Yahoo futures stay as a separate cross-check (live-ETF score vs ES/NQ/RTY score: AGREE/DISAGREE); Yahoo gold is recorded only. Up to 17 inputs, 10 live.

## r87 (2026-11-11)
Overnight direction score (user: "need a reliable indicator for direction overnight"). After 16:00 the macro reading rested on 3-4 thin ETFs, a frozen VIX and a reference that switches at 20:00. New `overnight.py`: SPY/QQQ/IWM fresh bid/ask midpoints vs the 16:00 close (Robinhood's last regular-hours trade), ES/NQ/RTY futures, USD/JPY and gold vs their 16:00 price (Yahoo, ~10 min delayed), Nikkei/Hang Seng while they trade, bitcoin. Score needs 5+ inputs; stale inputs are left out and named. Outside regular hours the day type now uses it (regular macro stays recorded and still anchors the opening tier). Logged every 5 min (`overnight`), on shadow trades, and shown by `macro` after hours. First reading: -0.67 from 11 inputs.

## r86 (2026-11-11)
Macro reliability (user: "is risk-off reliable?"). Overnight the reading used a 30-min-old HYG print (-3.2%, a risk-off vote) and the VIX, which stops updating at 16:15 (a stale risk-on vote). Now quotes older than 10 min, bid/ask spreads over 0.5% and VIX outside regular hours are left out; the log (`left_out`) and `macro` say what was left out and warn when the score rests on few votes.

## r85 (2026-11-11)
Macro readings: every 5-min reading is now logged (was every 30 min or on a change of side, which looked irregular). At 20:00 Robinhood's day change restarts from today's close; that reset logged fake `mag7_shock` events (AMZN/META/TSLA at 20:07) and a jump to -0.60: MAG7 moves are now compared only within one cycle. Reading cost: ~3 read-only Robinhood calls per reading, no Claude cost.

## r84 (2026-11-11)
`report` fixes: Equity and Max drawdown came from equity snapshots that stopped on 11-06 when learning mode replaced the strategy mode, so they showed $2,000.03 -> $2,000.03 and 0.0%. Now: first snapshot + every closed trade in order ($2,000.03 -> $1,993.45, matching Robinhood's buying power; max drawdown 1.37% / $27.42, realized). The "judge after 20+ trades" note only shows below 20 trades.

## r83 (2026-11-11)
New command `python -m trader mag7` (user request): MAG7 only. Fresh read-only quotes for AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA: price, day change and vote per name, the MAG7 score next to the macro score (agree/disagree), today's news shocks and logged MAG7 readings. Falls back to the trader's last saved reading when Robinhood is unreachable.

## r82 (2026-11-11)
MAG7 tracked as its own score (user: the 7 largest stocks can move the market like a macro indicator; NVDA dropped on news after 18:00 today). AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA are fetched with the macro ETFs; score = average vote (+/-0.3% on the day); a >= 1.5-point move within 15 min logs `mag7_shock`. Recorded with macro on macro/day_type/open_tier/reopen events and every shadow trade (with the rollover flag) so both are compared by context; `macro` shows it. Not used in decisions until the data supports it. CLAUDE.md: restarting is allowed when the user asks (commit first, verify the running version); builds update CLAUDE.md when the routine changes.

## r81 (2026-11-11)
18:00 ET futures reopen (/ES, /NQ; QQQ stands in, no futures quotes via the MCP): from 18:00 new buys wait until the reopen dip proves fake (QQQ back above its 17:55 price), QQQ holds 30 min above its post-18:00 low, or 15 min pass without a dip. 10-29..11-10: the dip was reclaimed by 19:00 on 4 evenings and kept drifting on 2 risk-on evenings, so the reclaim (not risk-on alone) is the signal. Open positions keep their exits.

## r80 (2026-11-11)
Opening rules by the strength of the macro risk-on signal (user: "+0.71 was strong; know when not to buy and wait for the drift to stabilize"). Replays 10-29..11-11:
- **Strong** (premarket 9:00-9:29 reading >= +0.6 and >= +0.3 now, not a down day): buy the opening dip (r79). All 5 such days positive (+0.19..+2.46%/trade).
- **Normal** (e.g. 11-02: +0.6 only at the open, premarket +0.2, then faded; 13 of 15 dip buys stopped): no dip buys, 15-min breakouts only.
- **Risk-off** (<= -0.5, e.g. 11-10 at -1.0): no opening setups; regular-hours buys wait until QQQ holds 30 min above its session low (>= 0.1% above it), then resume for the day. 11-10's 9:45-10:32 entries nearly all lost; QQQ bottomed at 12:45. Extended hours and shadow trades are not affected.

## r79 (2026-11-11)
From the 11-11 analysis and the user's direction ("no more fixed timing, signals only"; "on a risk-on day the opening dip is most likely fake"):
- **Exits are signals only:** removed the patient 120-min, fast/fast_ext 60-min limits and the 15:55 sale of opening trades.
- **Profit lock on every policy:** best gain >= 2% -> stop at entry +0.2% (MP went +2.5% -> loss); >= 3% -> keep 70% of the best gain. Replays: looser than this shook out ARM/ZM/ORCL.
- **Market rollover:** QQQ rallies >= 0.3% then falls >= 0.25% off its day high (11-11: ~2:00 pm) -> trades up >= 0.5% trail 0.5% under the price; new momentum entries take fast exits. 11-11 replay: open positions +$7.52 -> ~+$13.6.
- **Risk-on opening:** day type up + macro >= +0.5 -> buy the gappers' opening dip on the reclaim (stop 0.5% under the low), instead of breakouts bought before the dip (-$5.60 on 11-11). Breakout range 15 min (was 5).
- **Re-entry after a winning exit:** allowed on the pullback the same day (no new high needed).
- Shadow trades use the same exits (incl. the rollover) and record `dip` setups.

## r78 (2026-11-11)
Trade explanations (`trade_explained` in the feed) were cut at 400 characters mid-sentence. Now kept up to 1200, ending at a whole word with "..." if longer; the prompt asks for at most 90 words. Per-trade lesson lines use the 500-char lesson limit (was 220). Shared helper `learning.clip`.

## r77 (2026-11-11)
Review lessons were cut at 220 characters when saved, so `show` (and the planner and the next review, which read them back) got half-sentences. Now kept up to 500 characters, longer ones end at a word with "..."; the review prompt asks for at most 60 words per lesson. The current truncated lessons are replaced at the next review.

## r76 (2026-11-11)
`go` is replaced by `start`, `restart` and `stop` (user's request). `start` refuses if a trader is already running and points to `restart`; `restart` stops the running trader, then starts (what `go` did). The old low-level `start` (background launch with flags) is gone; `go` now only prints the new names. Same self-test, checks and startup as before.

## r75 (2026-11-11)
- `go` on a new version took ~8 min: the self-test of the start command waited the full 3-minute startup wait twice for a heartbeat a faked process never writes (since r70). The test now uses a 1-second wait; the full suite runs in ~70 s.
- A failed Robinhood reconnect now logs `network`: this PC offline / DNS failing / Robinhood not answering / login failed. On 11-11 the 5:50-6:53 am ET "Robinhood outage" was this PC's Wi-Fi (adapter roamed at 5:49 and 6:52; Windows DNS failed too); the 8:40 drop was Robinhood closing an 11.7-hour session (reconnected at once). No rate-limit or permission errors since 11-05: nothing points to the trader being flagged.
- `status` / `python -m trader` show when the running trader is an older version than the code on disk (restart needed); it used to print the code's version only.
No trading-rule change.

## r74 (2026-11-11)
`python -m trader macro` no longer fails when Robinhood is unreachable: it retries the connection 3 times (10 s apart), then shows the trader's last saved macro reading and its age. On 11-11 Robinhood's server was unreachable 5:50-6:53 am ET (live trader: 53 failed reconnects, then reconnected by itself); a `macro` run in that hour stopped with ConnectTimeout. No trading-rule change.

## r73 (2026-11-10)
New command `python -m trader macro` (user request): a fresh, read-only reading from Robinhood whenever it is run - each macro indicator (SPY, QQQ, IWM, HYG, XLY-XLP, RSP-SPY, IEF 10Y, VIX, bitcoin; SHY/TLT/USO/IBIT and the IEF-SHY curve recorded) with its change, vote and rule; the score and side; which day type macro alone points to; the day type with fresh breadth (watched list) and SPY; the running trader's day type and mode; and today's logged macro readings. No trading-rule change. CLAUDE.md step 6: tags are lightweight, so push the tag explicitly (`git push origin rNN`).

## r72 (2026-11-10)
Docs only, no trading-rule change. HANDOFF.md had drifted because builds only appended lines: the working agreement still said "no unasked fixes", open decisions still required user confirmation, "Current state" was frozen at 11-09 (last edited r59), and items were numbered 13..7. Rewritten to the current state (120 trades, net -$10.12, r71 live), open items renumbered and closed ones moved to an evidence log. CLAUDE.md build step 5 now requires rewriting these sections every build. Self-test "real records were not touched" no longer fails while the live trader is running (its own data/live and data/paper writes are excluded when its heartbeat is fresh).

## r71 (2026-11-10)
From r68's first live run (11-10 5:36-6:53 pm, after hours, down day, defensive mode): 0 trades - two bid orders (NVDA, PLTR) never filled in 3 min and a pick (ARM) waited an hour for a pullback. Bid orders now step up: bid for half the wait, then the midpoint for the other half, then cancel (still saves part of the spread, fills more often). In defensive mode (down days, extended hours) momentum alone is enough to enter (no wait for a pullback): small learning trades with fast exits. Market-wide quote scans (breadth, macro, shadow) no longer log stale quotes (191 lines in 77 min).

## r70 (2026-11-10)
No options needed: `python -m trader go` always starts LIVE, 24/5, with Claude Code first and the Claude API as backup (old --live/--code accepted and ignored). If Claude Code is unavailable, the trader still starts (API backup, or no Claude: trading never depends on it). Any Claude Code failure, not only the usage limit, falls back to the API within the daily backup cap. Read-only commands (status, log, report, lessons, why, show) use the live records by default; `--paper` selects paper records, `--api` forces API-only.

## r69 (2026-11-10)
Macro risk appetite (`trader/macro.py`), read every 5 min with the market check, also before the open: SPY, QQQ, IWM, RSP-SPY (breadth), HYG (credit), XLY-XLP (consumer), IEF/SHY/TLT (10Y/2Y proxies, curve), VIX (index quote vs previous daily close), bitcoin (crypto quote), USO (oil proxy for CL, recorded). Score in [-1, +1] from votes; it joins breadth and SPY in the day type: macro <= -0.5 makes a down day, >= +0.5 with breadth >= 45% an up day, and without breadth (early premarket) a strong macro score decides. On 11-06/09/10 the 9:25 reading separated the days (credit, consumer and a 10Y yield spike agreed with the down day; bitcoin and oil did not). Logged as `macro`; stored on every shadow trade (macro side) so `show` measures its value; shown in `status`.

## r68 (2026-11-10)
The playbook (`trader/playbook.py`, default `exit_mode: policy`; `regime`/`classic` kept for rollback), from the 11-06/09/10 analyses:
- Trend awareness: day type every 5 min from breadth (share of watched stocks above yesterday's close; premarket: gapping up) and SPY's day change: up (>=55%, SPY >= 0), down (<=40% or SPY <= -0.3%), neutral; 2 agreeing readings to change. A turn to down moves open trades to faster exits.
- Opening (up/neutral days): premarket starters 9:20-9:29 in the 3 strongest gappers (>= 1%, active, spread <= 0.5%); opening-range breakouts 9:35-11:00 in stocks up >= 1% (range from live quotes 9:30-9:35), bought at the ask, stop at the range low (max -3%), held to 15:55. Replays: breakouts +2.4%/trade, premarket +1.6%; holding beat early profit-taking and tight trails.
- Exits by context: patient (judge at 15 min: cut <= -0.5% or trail 1%; -1% emergency; max 2 h) for momentum on up/neutral days; fast (1 min, -0.2%, trail 0.5%) on down days; fast_ext (3 min, cut at a loss, trail 0.1%) in extended hours; hold_close for opening trades. Self-tuning: each context switches to the exit policy whose recent shadow average beats the default by 0.05%/trade over 50+ shadow results (logged as policy_choice).
- Never switched off: full mode (regular, up/neutral) up to 15 positions; defensive mode (down day or extended hours) up to 3, tightest spreads, entries at the bid (cancelled if not filled in 1 / 3 min), fast exits. Giving back half the day's best total limits to 3 positions instead of stopping. Leaders preferred, not required. Window/breadth guards and the extended-hours spread-vs-move block are off in the playbook. Fridays: buys until 3:30 pm and after hours, flat 3:50-4 pm and 7:45-8 pm.
- Shadow trades score the four playbook policies per context (entry kind, hours, day type); opening setups are shadowed whether bought or not; the live rule's shadow result is the policy actually used.

## r67 (2026-11-10)
Exits follow the market's direction (SPY: 5-min momentum on, or above VWAP and up on the day = "up"; else "weak"; logged as market_regime). Up: stop -1%, once up 1% the stop trails 1% under the high, max 120 min. Weak: take +0.3%, stop -0.25%, max 15 min. A turn from up to weak applies at once. Starting values from the 11-06..11-10 exit search (rally days paid for holding 45-120 min, the down day for exiting within minutes); the classic exits remain as management.exit_mode: classic.
Shadow trades (`learnshadow.py`): every 5 min each active momentum stock gets a virtual entry (also while real buys are stopped or limited), scored every minute on live quotes under the live rule and 12 alternative exits, spread charged; `show` compares them (this cycle / all, by market direction, leaders, hours), `status` counts them. Real trades stay at 1 share until 100+ shadow trades show a positive average for the live rule.
Paper broker keeps prices from every quote request in a loop (it filled against the last request only).

## r66 (2026-11-10)
From the 11-10 review (33 trades since r62, net -$11.12; 9 buys in 16 min on one market bounce; bought stocks flat on the day; 15 re-entries -$4.81; INTC +2.76% ended +$0.05):
(A) Leaders only: a candidate needs momentum on, volume rising, and a day gain >= 1% and >= 1 point over SPY (Robinhood previous close); ranked by strength vs SPY, learned score as tiebreak; re-checked at the buy (a faded pick is dropped). The scan no longer falls back to "any candidate" (that also bypassed the re-entry rules).
(B) Pacing: at most 2 new buys per 15 min.
(C) Weak market: under 25% of active stocks up on the day (checked every 5 min) -> at most 3 open positions.
(D) Re-entry at most once per stock per day, and only after a new session high above the high at the exit.
(E) Up >= 1%: the stop follows at half the gain.

## r65 (2026-11-10)
Robinhood session recovery: on 11-10 at 04:09 ET the MCP session died; every call timed out (30 s) and every loop failed for 2 hours (204 errors, the open SMCI position unmanaged) while a fresh connection worked at once. Now 2 dead-session errors in a row (timeout or broken stream) open a new session from the saved login, at most once a minute; logged as connection_lost / reconnected / reconnect_failed. Rejected requests are not treated as a dead session.

## r64 (2026-11-10)
Spread vs move: a buy also needs the quoted spread <= half the stock's normal 5-minute move (ATR; `management.spread_atr_max`). Overnight on 11-10 spreads were 1-3x the move and all 8 trades lost about the spread on ordinary wiggles.
Separate learning for regular (9:30-16:00) and extended hours (pre, after, overnight), by entry time: picks are ranked with the current hours' weights; both sets are rebuilt from the trade history on the first start, so thin-hours trades no longer teach the regular-hours weights (one night had flipped near_vwap/upper_range). `show` lists both sets. Reading the weights (status/show/why) never rewrites the file; only the trader saves the split.

## r63 (2026-11-09)
Buying-power shortfalls are no longer silent: a ready buy skipped for cash (`buy_skipped_cash`), a buy smaller than the size rule (`size_cut_cash`) and candidates priced above the buying power (`pick_skipped_cash`) are logged once per stock per 30 min; `show` (per cycle, vs previous) and `why` (today) count them together with Robinhood's buying-power rejections.

## r62 (2026-11-09)
From the 11-06/11-09 pullback review (64 entries, 4,776 momentum bars, live spreads):
(a) A pullback counts only within 2 five-minute ATRs of VWAP (entries further above VWAP: 35 trades, -$9.33; within: 29, +$9.35); no exploration buy while extended - the pick is dropped and rests an hour.
(b) "Momentum gone" also needs a close below VWAP (2 closes under the 20-EMA alone is noise: the same entries held 60 min averaged +0.31% vs +0.20% with these exits).
(c) New learned signals near_vwap and upper_range (top 10% of the session range), starting at weight 0; the entry's VWAP distance and range position are recorded.
(d) Exited stocks stay watched: inside the 6 h they can be re-entered only at a deep pullback (momentum on, within 1 ATR of VWAP), tagged "re-entry (deep pullback)". Failed-buy rests are kept separately (`backoff`).
(e) Volume minimums replaced by a $2k/5 min floor in every session (orders are $5-$400); trades in 9 of 12 bars kept.
Spread rule: buys only when the quoted spread is <= 0.25% (regular) / 0.5% (extended), paying the ask; discretionary sells wait while the spread is over 0.5% / 1% (max 30 min), then sell at the bid; stops and the Friday close sell at the bid at once. Spread at entry is recorded. Quote bid/ask kept across calls with a 2-minute freshness limit.

## r61 (2026-11-09)
Up to 5 candidates (management.learn_max_picks) are watched at once for their pullback instead of one at a time for up to an hour; still at most one buy per loop and nothing new until it fills; an empty scan is repeated after a minute, not every loop.
Review runaway fixed: on 11-09 a review reply cut off by the API backup's 800-token limit (and empty Claude Code replies) failed, stayed "due", and was retried every loop (~75 calls, the whole $1 backup cap in an hour). Reviews on the API now get 2000 tokens, a failed review waits 30 min, and engine switches are logged at most every 30 min per task.

## r60 (2026-11-09)
Premarket and the open were blind: Robinhood rejects bar answers over 1 MB, and every 10-stock x 7-day request was over it, so the scan silently used Yahoo bars, which have zero premarket/overnight volume -> "too thin" all morning. Requests are now sized to fit (one stock per call for 7 days, ~6 per call for the 30-hour scan), halved and retried if still too big; failures and Yahoo fallbacks are logged. The regular session needs 2 bars (not 6) to pass the activity check, so entries can start ~9:40 instead of 10:00.
Approved rules: break-even stop once up max(0.5%, 1/4 daily range); day's gains protected (best total incl. open positions >= $2, half given back -> no new buys that day); time windows with 20+ trades and a net loss allow at most 3 open positions; a rejected buy rests that stock for an hour; day total (realized + open) logged every 5 min and shown by `show`/`status`, plus results by time window of entry.

## r59 (2026-11-09)
New `python -m trader show [YYYY-MM-DD]`: what the trader learned in a cycle (trading day, overnight before it included) vs the previous one: results side by side (incl. best running total and how much was given back), signal-weight changes (replayed from the trade history), win/loss by signal at entry, new lessons, and a plan check (6 h re-entry, max positions, Friday rule, late momentum exits, orders retried over and over).
Cosmetics: `status` and the dashboard show learning-mode facts (positions, size, cooldown, today's closed trades) instead of strategy-mode leftovers; the `started` record states the current size and stock limit instead of "1 share per stock".

## r58 (2026-11-09)
Safeguards against doubled positions: positions read across all pages; a position must be missing on 3 fresh reads before it counts as gone; fresh account check before every buy.

## r57 (2026-11-09)
Minimum trading activity per session ($50k/5 min regular, $10k pre/after, $5k overnight; 9 of 12 bars), at pick and at buy.

## r54-r56 (2026-11-09)
Bars from Robinhood `get_equity_historicals` (5minute, bounds 24_5, fallback extended, then Yahoo); overnight bars as their own session; Windows file-lock retries; `bars` command.

## r53 (2026-11-09)
API backup for trade explanations when Claude Code hits its 5-hour limit (no web search, $1/day cap).

## r51-r52 (2026-11-09)
Robinhood lists re-read every 30 min. Sells recorded only with real fills; unfilled sells cancelled and resent after 5 min. Learning-mode `why`.

## r49-r50 (2026-11-09)
Friday rule (no buys after 2:30 pm, flatten from 3:50 pm). Overnight-ineligible stocks kept for day sessions; pick scans the whole universe.

## r47-r48 (2026-11-06)
Momentum trading in learning mode (buy pullbacks in momentum, exit when momentum is gone/stalls/never starts). Whole-share integer quantities; rejection reasons logged.

## r40-r46 (2026-11-06)
Positions from `get_equity_positions`; adoption of untracked shares; entry context rebuilt at the real fill time; real fills for entry/exit; batched quotes; share size grows with a profitable record.

## r37-r39 (2026-11-06)
Learning mode: one share per stock, context (ranges, POCs, VWAPs, SMAs, HVN/LVN), feature-weight learning, context profit-taking, loose and trailing stops.

## r23-r36 (2026-11-05/06)
Dynamic universe (Yahoo screens, then the user's Robinhood lists with 24-hour eligibility), per-stock limits, approval check, engine selection fixes, heartbeat/startup diagnostics, session keys for premarket/after-hours bars.

## r1-r22 (2026-11-01..05)
Two-layer design (Claude plans, code executes), Robinhood MCP adapter, risk limits, self-learning, backtests, evolution, champion/challenger, usage governor, `go` one-command autopilot.
