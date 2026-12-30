"""(r101) Market sell-off reversal setup (multi-day; buys in regular hours only).

On a day SPY is down <= SPY_DAY_MAX vs the previous close near the close: of the TOP_LOSERS liquid S&P 1500 stocks (20-day
average dollar volume >= MIN_DOLLAR_VOL, price >= MIN_PRICE, traded 24 hours at Robinhood) with the biggest drop on the day,
buy at 15:50-15:57 the N_PICKS with the highest beta. Sell at the close HOLD_DAYS trading days later, or on day EXT_DAYS if
SPY is then under its level at the buy; all at the close of a day SPY is up RALLY_SELL_PCT or more. Stop at -STOP_PCT.
RULES.md (S, L, E, X) is the reference.

Evidence for the first version, the 5 biggest losers without beta (data/research/edges.py, edges2.py; 3 years of daily bars, S&P 1500, per signal day, 0.2% costs):
SPY <= -1.0%: 69 days +2.68%/signal (t=3.1), halves +2.34/+3.00, every year positive (2024 +2.8, 2025 +2.3,
2026 +3.1); vs all liquid stocks over the same 5 days +2.0%. SPY <= -1.5%: +4.1%; <= -2%: +5.3%. Large caps only
(>= $100M/day): +3.3% (t=2.9). First day of each sell-off only (20 episodes): +2.75% (t=1.9).
Caveats: survivorship (today's index members; strongest for losers), no real crash in the sample, holidays are
skipped when counting the hold (r102, NYSE calendar in common.py); on a 13:00 early close the 15:50 times move
to 12:50."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
NAME = "selloff"
EKIND = "selloff"
POLICY = "so_5d"
HOLDS_OVERNIGHT = True
SPY_DAY_MAX = -1.0           # % vs previous close at the buy time
N_PICKS = 5
MIN_DOLLAR_VOL = 20e6        # 20-day average close x volume
MIN_PRICE = 5.0
PREP_FROM = 8 * 60           # liquid list built once a day from 8:00
BUY_FROM, BUY_UNTIL = 15 * 60 + 50, 15 * 60 + 57      # buy near the close (the backtest bought at the close); (r166, E6) none from 15:57:00
HOLD_DAYS = 5                # trading days
EXT_DAYS = 10                # (r121) hold to day 10 if SPY is below its entry level on day 5
SELL_FROM = 15 * 60 + 50     # sold near the close of the last day
STOP_PCT = 20.0             # (r104, was 15) replay: none +2.68%, -20% +2.70% (worst day -11.6%), -15% +2.44%, -10% +2.00%
SPREAD_CAP = 0.006
# (r137) data/research/review/r137_retest.out, 1993-2026, 1,066 signals; the rally exit is the user's exception (t 1.5)
TOP_LOSERS = 20             # picks: the N_PICKS highest-beta stocks among the TOP_LOSERS biggest liquid losers
                            # (+0.53%/signal vs the 5 biggest losers, t 2.9, all four periods positive)
MIN_COVERAGE = 0.9           # (r149) decide only with fresh quotes for >= 90% of the liquid list
QUOTE_KEEP_S = 90            # (r155) a quote of the list is used for the ranking at most this long after it was read
FRESH_S = 10                 # (r155) a buy needs a price read at most this long ago; older: read again first
RALLY_SELL_PCT = 3.0        # sell every sell-off position at the close when SPY is up >= 3% on the day
                            # (+0.22%/signal given the beta picks, t 1.5; selling on +1..2% days lost, t -1.6..-2.2)


def market_ok(spy_day: float | None) -> bool:
    return spy_day is not None and spy_day <= SPY_DAY_MAX


def picks(day_chg: dict, liquid, n: int = N_PICKS) -> list[str]:
    """The n liquid stocks with the biggest drop today (day_chg in %), worst first."""
    liq = set(liquid)
    c = [s for s, g in day_chg.items() if g is not None and s in liq]
    return sorted(c, key=lambda s: day_chg[s])[:n]


def beta_order(losers: list, betas: dict, top: int = TOP_LOSERS) -> list:
    """(r137) Buy order: the `top` biggest losers by beta, highest first (those without a beta after them),
    then the rest of the losers in loss order (fallbacks when a pick is held or skipped)."""
    head = list(losers[:top])
    with_b = sorted([x for x in head if betas.get(x) is not None], key=lambda x: -betas[x])
    return with_b + [x for x in head if betas.get(x) is None] + list(losers[top:])


def days_held(entry_ts: float, today: dt.date) -> int:
    """Trading days from the entry date to today (weekends and exchange holidays skipped, r102)."""
    from .common import trading_day
    d0 = dt.datetime.fromtimestamp(entry_ts, NY).date()
    n, d = 0, d0
    while d < today:
        d += dt.timedelta(days=1)
        if trading_day(d):
            n += 1
    return n


def extend(spy_now: float | None, spy_entry: float | None) -> bool:
    """(r121) Hold to EXT_DAYS when SPY is still below its level at the entry on day HOLD_DAYS (sell-off went on).
    data/research/review/hold_streak.out: 24 of 68 signals; day 10 vs day 5 +2.03%/signal (t=2.1, better 16/24,
    halves +2.53/+1.54); whole setup +3.58% vs +2.87% (t=2.0, halves +0.82/+0.62)."""
    return bool(spy_now and spy_entry and spy_now < spy_entry)


def stop_px(entry: float | None) -> float | None:
    """(RULES.md X4) The price from which on the position is sold, not rounded. None: no average cost known, so no stop."""
    return entry * (1 - STOP_PCT / 100) if entry else None


def stopped(entry: float | None, px: float) -> bool:
    stop = stop_px(entry)
    return stop is not None and px <= stop + 1e-9         # 1e-9: exactly 20% under is not lost to float error


def exit_reason(entry: float, px: float, entry_ts: float, today: dt.date, now_hm: int,
                spy_now: float | None = None, spy_entry: float | None = None,
                spy_day: float | None = None, extended: bool | None = None) -> str | None:
    """extended: the day-5 decision of rule X2 once it was made (True = hold to day 10); None = decide from SPY now.
    entry 0: Robinhood gives no average cost (X9); no stop, the other exits work."""
    if stopped(entry, px):
        return f"stop: {(px / entry - 1) * 100:+.2f}% (sell-off reversal, -{STOP_PCT:.0f}% limit)"
    gain = f"{(px / entry - 1) * 100:+.2f}%" if entry else "gain not known: no average cost"
    n = days_held(entry_ts, today)
    if n >= 1 and now_hm >= SELL_FROM and spy_day is not None and spy_day >= RALLY_SELL_PCT:
        return (f"rally: SPY {spy_day:+.2f}% today (>= +{RALLY_SELL_PCT:.0f}%), sell-off position sold at the close "
                f"on day {n} ({gain})")
    if n >= HOLD_DAYS and now_hm >= SELL_FROM:
        if n < EXT_DAYS and (extend(spy_now, spy_entry) if extended is None else extended):
            return None
        return f"time: sell-off reversal held {n} trading days ({gain})"
    return None


def nth_day(d: dt.date, n: int) -> dt.date:
    """The n-th trading day after d."""
    from .common import trading_day
    while n:
        d += dt.timedelta(days=1)
        n -= trading_day(d)
    return d


def entry_date(entry_ts: float) -> dt.date:
    return dt.datetime.fromtimestamp(entry_ts, NY).date()


def yahoo_spy_close(day: dt.date) -> float | None:
    """SPY's regular close on `day`, None on a day without trading (spy_entry of shares taken over, X9, and of positions from before r121)."""
    import yfinance as yf
    from .universe import quiet
    with quiet():
        df = yf.download("SPY", start=day.isoformat(), end=(day + dt.timedelta(days=1)).isoformat(),
                         interval="1d", progress=False, auto_adjust=False)
    if df is None or not len(df):
        return None
    v = df["Close"].iloc[0]
    return float(v.iloc[0] if hasattr(v, "iloc") else v)


def yahoo_liquid(symbols: list) -> list[str]:
    """Live default: stocks with 20-day avg dollar volume >= MIN_DOLLAR_VOL and price >= MIN_PRICE (completed days)."""
    import yfinance as yf
    from .universe import quiet
    today = dt.datetime.now(NY).date()
    out = []
    for k in range(0, len(symbols), 500):
        ch = symbols[k:k + 500]
        try:
            with quiet():
                df = yf.download(ch, period="2mo", interval="1d", progress=False, group_by="ticker",
                                 auto_adjust=False, threads=True)
        except Exception:
            continue
        for s in ch:
            try:
                d = df[s].dropna(subset=["Close", "Volume"])
                d = d[[t.date() < today for t in d.index]][-20:]
                if len(d) >= 15 and float(d.Close.iloc[-1]) >= MIN_PRICE \
                        and float((d.Close * d.Volume).mean()) >= MIN_DOLLAR_VOL:
                    out.append(s)
            except Exception:
                continue
    return out


def yahoo_betas(symbols: list) -> dict:
    """(r126) {sym: beta}: 60 completed daily returns vs SPY (>= 40 needed). r137: also ranks the live picks."""
    import yfinance as yf
    import numpy as np
    from .universe import quiet
    today = dt.datetime.now(NY).date()
    syms = sorted(set(symbols) | {"SPY"})
    cl = {}
    for k in range(0, len(syms), 400):                  # (r137) the whole liquid list in the morning: chunks
        ch = sorted(set(syms[k:k + 400]) | {"SPY"})
        try:
            with quiet():
                df = yf.download(ch, period="5mo", interval="1d", progress=False, group_by="ticker",
                                 auto_adjust=False, threads=True)
        except Exception:
            continue
        for s_ in ch:
            try:
                d = df[s_]["Close"].dropna()
                cl[s_] = d[[x.date() < today for x in d.index]]
            except Exception:
                continue
    if "SPY" not in cl:
        return {}
    spy = cl["SPY"].pct_change().dropna()[-60:]
    out = {}
    for s_ in symbols:
        if s_ not in cl:
            continue
        r = cl[s_].pct_change().dropna()
        j = spy.index.intersection(r.index)
        if len(j) < 40:
            continue
        x, y = spy.loc[j].values, r.loc[j].values
        out[s_] = float(np.cov(x, y)[0, 1] / np.var(x, ddof=1))
    return out


def betas_from_daily(bars: dict, symbols: list, today: dt.date) -> dict:
    """(r128) {sym: beta} from {sym: {date: (o, l, c)}}: 60 completed daily returns vs SPY (>= 40 needed)."""
    import numpy as np

    def rets(m):
        ds = sorted(d for d in m if d < today)
        return {b: m[b][2] / m[a][2] - 1 for a, b in zip(ds, ds[1:]) if m[a][2]}
    spy = rets(bars.get("SPY") or {})
    days = sorted(spy)[-60:]
    out = {}
    for s_ in symbols:
        r = rets(bars.get(s_) or {})
        j = [d for d in days if d in r]
        if len(j) < 40:
            continue
        x, y = np.array([spy[d] for d in j]), np.array([r[d] for d in j])
        out[s_] = float(np.cov(x, y)[0, 1] / np.var(x, ddof=1))
    return out


def rh_betas(broker, symbols: list) -> dict:
    """(r128) Betas from Robinhood daily bars over the trader's own connection (about 5 months, 1 call per 50)."""
    today = dt.datetime.now(NY).date()
    bars = broker.daily_bars(sorted(set(symbols) | {"SPY"}), today - dt.timedelta(days=150))
    return betas_from_daily(bars, symbols, today)


def beta_record(t, order: list, chg: dict, spy_day: float, bought: list, px: dict, known: dict | None = None) -> None:
    """(r126, user 11-23) After the buys: beta and own-news part (day % - beta x SPY %) of the top 20 losers,
    stored on the bought positions and logged (`selloff_beta`) with the 5 highest-beta of the 20 (the unproven
    alternative, beta_pick.out). Never affects trading; any error only skips the record."""
    from .common import log
    try:
        top = list(order[:20])
        syms = sorted(set(top) | set(bought))
        loader = getattr(t, "so_beta_loader", None)
        b, src = {}, "test"
        if known and all(x in known for x in syms):
            b, src = dict(known), "morning list"
        elif loader:
            b = loader(syms) or {}
        else:
            if hasattr(t.broker, "daily_bars"):              # Robinhood first, Yahoo if that fails
                try:
                    b, src = rh_betas(t.broker, syms), "Robinhood"
                except Exception:
                    b = {}
            if len(b) < len(syms) // 2:
                b, src = {**yahoo_betas(syms), **b}, "Yahoo"
        rows = []
        for s_ in top:
            if s_ in b and chg.get(s_) is not None:
                own = chg[s_] - b[s_] * spy_day
                rows.append((s_, round(chg[s_], 2), round(b[s_], 2), round(own, 2)))
        alt = [r[0] for r in sorted(rows, key=lambda r: -r[2])[:N_PICKS]]
        for s_ in bought:
            p_ = t.state["positions"].get(s_)
            if p_ is not None and s_ in b:
                p_["beta"] = round(b[s_], 2)
                p_["own_pct"] = round(chg[s_] - b[s_] * spy_day, 2) if chg.get(s_) is not None else None
        log("selloff_beta", spy_day=round(spy_day, 2), bought=list(bought), high_beta_alt=alt,
            alt_px={s_: px.get(s_) for s_ in alt},
            top20=[{"s": r[0], "day": r[1], "beta": r[2], "own": r[3]} for r in rows],
            source=src, note="r137: the picks are the highest-beta of the top 20 losers")
    except Exception as e:
        log("selloff_beta_error", error=repr(e)[:160])


def all_day_filter(t, liq: list) -> tuple[list, list, list]:
    """(r150, user 12-10) Only stocks Robinhood trades 24 hours (all_day_tradability) can be picks: the user
    does not want sell-off positions that cannot be sold overnight. Checked once at 8:00 for the whole list.
    Returns (kept, dropped, unknown). Unknown stays in the list and is checked again before its buy."""
    from .common import log
    tl = getattr(t, "so_allday_loader", None) or getattr(t.broker, "tradability", None)
    if not liq or tl is None:
        return liq, [], []
    try:
        tr = tl(liq) or {}
    except Exception as e:
        log("selloff_error", error=("24-hour check: " + repr(e))[:160])
        tr = {}
    ok = {s_: (tr.get(s_) or {}).get("overnight") for s_ in liq}
    dropped = [s_ for s_ in liq if ok[s_] is False]
    unknown = [s_ for s_ in liq if ok[s_] is None]
    return [s_ for s_ in liq if ok[s_] is not False], dropped, unknown


def all_day_ok(t, s: str) -> bool:
    """(r150) Buy check for a pick whose 24-hour eligibility was unknown at 8:00: asked once; still unknown or
    not eligible = skipped (the next pick is bought)."""
    from .common import log
    st = t.state.get("so", {})
    if s not in (st.get("allday_unknown") or []):
        return True
    seen = st.setdefault("allday_seen", {})
    if s not in seen:
        tl = getattr(t, "so_allday_loader", None) or getattr(t.broker, "tradability", None)
        try:
            seen[s] = ((tl([s]) or {}).get(s) or {}).get("overnight") if tl else None
        except Exception:
            seen[s] = None
        if seen[s] is not True:
            log("selloff_skip", ticker=s, reason="not tradable 24 hours" if seen[s] is False
                else "24-hour eligibility unknown", effect="the next pick is bought instead")
    return seen[s] is True


def _rate_limited(t) -> bool:
    import time
    return time.time() < (getattr(t.broker, "throttled_until", 0) or 0)


def _read_missing(t, keep: dict, syms: list) -> list:
    """(r155) Quote the stocks without a quote of the last QUOTE_KEEP_S seconds, 50 per request. A rate limit ends the
    round; what was read is kept, so the next loop asks only for the rest. (12-10 replay: starting over after every
    rate limit never reached 90% of the list.) Returns the errors."""
    errs = []
    want = [s for s in syms if s not in keep or t.clock() - keep[s][1] > QUOTE_KEEP_S]
    for k in range(0, len(want), 50):
        ch = want[k:k + 50]
        try:
            got = t.broker.quotes(ch) or {}
        except Exception as e:                       # (r149) one bad batch must not end the whole check
            errs.append(repr(e)[:120])
            continue
        if not got and _rate_limited(t):
            break
        keep.update({s: (p_, t.clock()) for s, p_ in got.items() if p_})      # not in the reply: asked again next loop
    return errs


def _fresh_price(t, keep: dict, s: str, following: list) -> tuple[float | None, bool]:
    """(r155) (price of s read at most FRESH_S seconds ago or None, stop): an older price is never used for an order.
    Reads the next candidates in the same request. None = not readable, take the next pick; stop = rate limit or
    connection trouble, nothing can be read now: same pick next loop."""
    if s in keep and t.clock() - keep[s][1] <= FRESH_S:
        return keep[s][0], False
    for ch in ([s] + [x for x in following if x != s][:49], [s]):      # one bad symbol must not block the others
        try:
            got = t.broker.quotes(ch) or {}
        except Exception:
            if _rate_limited(t):
                return None, True
            continue
        if not got and _rate_limited(t):
            return None, True
        keep.update({x: (got.get(x), t.clock()) for x in ch})
        return keep[s][0], False
    t._so_read_errors = getattr(t, "_so_read_errors", 0) + 1
    return None, t._so_read_errors >= 3


def run(t, session) -> None:
    """Entry step, called every loop by LearnTrader (t)."""
    from .common import log, record
    from . import gapdown as GD
    from .common import close_clock
    from .learnmode import cycle_of
    hm, cyc = t._et_hm(), cycle_of(t.clock())
    hm_c = close_clock(t.et_now())                    # (r102) close-relative: 12:50 on a 13:00 early close
    st = t.state.setdefault("so", {})
    if session in ("premarket", "regular") and hm >= PREP_FROM and st.get("cycle") != cyc:
        loader = getattr(t, "so_liquid_loader", None) or yahoo_liquid
        try:
            liq = list(loader(GD.pool()) or [])
        except Exception as e:
            log("selloff_error", error=repr(e)[:160])
            liq = []
        liq, dropped, unknown = all_day_filter(t, liq)
        betas = {}
        if liq:                                       # (r137) betas of the whole list, before the 15:50 rush
            bl = getattr(t, "so_beta_loader", None) or yahoo_betas
            try:
                betas = {k_: round(v_, 3) for k_, v_ in (bl(liq) or {}).items()}
            except Exception as e:
                log("selloff_error", error=("betas: " + repr(e))[:160])
        st.clear()
        st.update({"cycle": cyc, "liquid": liq, "done": False, "bought": [], "betas": betas,
                   "allday_unknown": unknown})
        log("selloff_list", stocks=len(liq), betas=len(betas), not_24h=len(dropped), not_24h_unknown=len(unknown),
            rule=f"bought at 15:50 only if SPY is down <= {SPY_DAY_MAX}% on the day: the {N_PICKS} highest-beta "
                 f"of the {TOP_LOSERS} biggest losers")
        record("selloff_list", names=liq, betas=betas, not_24h=dropped, unknown_24h=unknown)      # (r160) for the audit
        t._save()
    if session != "regular" or st.get("done") or hm_c < BUY_FROM:
        return
    if st.get("cycle") != cyc or not st.get("liquid"):
        return
    if hm_c >= BUY_UNTIL:
        _buying_over(t, st)
        return
    q = t.broker.quotes(["SPY"]) or {}
    spy_day = GD.gap_pct(q.get("SPY"), t.broker.prev_close("SPY"))
    if spy_day is None:
        return
    if not market_ok(spy_day) and not st.get("order"):    # (r161, E1) once the picks are ranked the signal stands
        log("selloff_no_signal", spy_day=round(spy_day, 2), needs=SPY_DAY_MAX, effect="no sell-off buys today")
        st["done"] = True
        t._save()
        return
    syms = st["liquid"]
    keep = t.__dict__.setdefault("_so_quotes", {})      # {stock: (price or None, time read)}
    if st.get("order"):
        _buy_picks(t, session, st, q, spy_day, keep)      # (r155) ranked once: only the buys are left
        return
    errs = _read_missing(t, keep, syms)
    px = {s: keep[s][0] for s in syms if s in keep and keep[s][0] and t.clock() - keep[s][1] <= QUOTE_KEEP_S}
    t._px = {**(getattr(t, "_px", {}) or {}), **px}
    chg = {s: GD.gap_pct(px.get(s), t.broker.prev_close(s)) for s in syms}
    have = sum(1 for s in syms if chg.get(s) is not None)
    if have < MIN_COVERAGE * len(syms):
        # (r149) 12-10: rejected and throttled quote batches left only the A-B stocks, and the "20 biggest
        # losers" were ranked from those. With part of the list the picks are wrong: wait and retry next loop.
        if t.clock() - st.get("wait_logged", 0) >= 60:
            st["wait_logged"] = t.clock()
            log("selloff_wait", spy_day=round(spy_day, 2), quotes=have, of=len(syms), errors=errs[:2],
                effect=f"picks decided only with quotes for >= {MIN_COVERAGE:.0%} of the list; retrying")
        st["waiting"] = {"spy_day": round(spy_day, 2), "quotes": have, "of": len(syms)}
        t._save()
        return
    losers = picks(chg, syms, n=len(syms))
    betas = st.setdefault("betas", {})
    top = losers[:TOP_LOSERS]
    if sum(1 for x in top if x in betas) < len(top) // 2 and not st.get("beta_retry") and hasattr(t.broker, "daily_bars"):
        st["beta_retry"] = True                        # morning betas missing: Robinhood, once
        try:
            betas.update({k_: round(v_, 3) for k_, v_ in rh_betas(t.broker, top).items()})
        except Exception as e:
            log("selloff_error", error=("betas at 15:50: " + repr(e))[:160])
    order = beta_order(losers, betas)
    st["order"], st["chg"] = order, {s: round(chg[s], 4) for s in order}
    record("selloff_ranking", spy_day=round(spy_day, 3), quotes=have, of=len(syms), buy_order=order[:TOP_LOSERS + 5],
           losers=[[s, round(chg[s], 3), betas.get(s)] for s in losers])         # (r160) also when no buy round finishes
    if not st.get("signal_logged"):
        log("selloff_signal", spy_day=round(spy_day, 2), first=[f"{s} {chg[s]:+.1f}%" for s in losers[:8]],
            picks_by_beta=[f"{s} beta {betas[s]:.2f} {chg[s]:+.1f}%" for s in order[:N_PICKS] if s in betas])
        st["signal_logged"] = True
    _buy_picks(t, session, st, q, spy_day, keep)


def _buy_picks(t, session, st, q, spy_day, keep) -> None:
    """The buys, in the order ranked once at the signal (r155), each at a price just read."""
    from .brokers import AccountUnknown
    from .common import log
    order, chg, betas = st["order"], st["chg"], st.setdefault("betas", {})
    bought = st.setdefault("bought", [])
    st["spy_day"] = spy_day
    t._so_read_errors = 0
    for i_, s in enumerate(order):
        if len(bought) >= N_PICKS:
            break
        if s in bought:
            continue
        held = t.state["positions"].get(s)
        if held is not None:
            if held.get("ekind") == "gapdown" and held.get("filled") and not held.get("selling") and all_day_ok(t, s):
                # (r159, RULES.md E3) only if Robinhood confirms 24-hour trading; otherwise sold today as a gap-down position
                # (r109, user's idea) today's gap-down pick is also one of today's biggest losers: hand it over.
                # It is kept as a sell-off position (5 days from now, -20% stop from its real entry) instead of
                # being skipped here and sold at 15:55. Replay: +11.2% vs +1.6% for the next-ranked stock bought
                # instead (12 picks on 11 days, t=3.2, better on 11 of 12; data/research/review/handover.out).
                held.update({"ekind": EKIND, "policy": POLICY, "bought_at": held.get("at"), "at": t.clock(),
                             "kind": f"{held.get('kind')} -> handed over to sell-off (SPY {spy_day:+.2f}%: "
                                     f"{s} {chg[s]:+.2f}% today, hold {HOLD_DAYS} days)"})
                held["spy_entry"] = q.get("SPY")
                if not any(p_.get("ekind") == EKIND for x_, p_ in t.state["positions"].items() if x_ != s):
                    t.state.pop("slot_lock", None)
                if not t.state.get("slot_lock"):       # (r159, S4) the first pick of a signal: the slot is locked now
                    try:
                        t._setup_want(held.get("entry") or 1.0)
                        t.state["slot_lock"] = t._slot
                    except AccountUnknown:             # (r162, S7) locked at the next pick, once the account is known
                        pass
                bought.append(s)
                log("handover", ticker=s, to=EKIND, day_pct=round(chg[s], 2), entry=held.get("entry"),
                    effect=f"kept {HOLD_DAYS} trading days as a sell-off pick; not sold at 15:55")
            elif s not in st.setdefault("held_logged", []):
                st["held_logged"].append(s)            # (r160) for the audit of rule L3
                log("selloff_skip", ticker=s, reason=f"already held ({held.get('ekind')})", effect="the next pick is bought instead")
            continue                                   # otherwise held: take the next pick
        if not all_day_ok(t, s):
            continue                                   # (r150) not tradable 24 hours: the next pick
        if t.clock() < (t.state.get("backoff") or {}).get(s, 0):
            continue                                   # rejected within the last hour: the next pick
        px, stop = _fresh_price(t, keep, s, [x for x in order[i_ + 1:i_ + 80] if x not in bought
                                             and x not in t.state["positions"]])
        if stop:
            break
        if px is None:
            if t.clock() - st.setdefault("no_price", {}).get(s, -1e18) > 600:
                st["no_price"][s] = t.clock()
                log("selloff_skip", ticker=s, reason="no fresh price", effect="the next pick is bought instead")
            continue
        t._px = {**(getattr(t, "_px", {}) or {}), s: px}
        t._buy_throttled = t._buys_held = False
        t._spy_at_buy = q.get("SPY")                   # (r121, r164) saved with the order, for the extended hold
        if t._buy_now(s, px, session, EKIND,
                      f"market sell-off day (SPY {spy_day:+.2f}%): {s} {chg[s]:+.2f}% today"
                      + (f", beta {betas[s]:.2f}" if s in betas else "")
                      + (f" (highest-beta of the {TOP_LOSERS} biggest losers)" if s in betas and i_ < TOP_LOSERS
                         else "" if i_ < TOP_LOSERS else f" (not among the {TOP_LOSERS} biggest losers: next in line)")
                      + f", hold {HOLD_DAYS} days",
                      None, SPREAD_CAP):
            if s not in bought:                        # (r164, RULES.md O6) normally added when the order was saved
                bought.append(s)
        elif getattr(t, "_buy_throttled", False) or getattr(t, "_buys_held", False):
            break                                      # (r149) Robinhood rate limit: same pick next loop, not the next one
                                                       # (r155) account guard / waiting for cash: no pick can be bought now
    unsure = any(p_.get("unsure") and s_ in bought          # (r162, O6) may still drop out
                 for s_, p_ in t.state["positions"].items())
    if len(bought) >= N_PICKS and not unsure:
        if any(s_ in bought and not p_.get("filled") for s_, p_ in t.state["positions"].items()):
            st["open_buys"] = {"order": order, "chg": chg}      # (r165, RULES.md B6) a `pause` can still cancel one: `reopen`
        _picks_done(t, st)
    t._save()


def _picks_done(t, st) -> None:
    order, chg, bought = st.pop("order"), st.pop("chg"), st.get("bought") or []
    st["done"] = True
    if bought and st.get("spy_day") is not None and not st.get("beta_logged"):
        st["beta_logged"] = True
        beta_record(t, sorted(order, key=lambda x: chg[x]), chg, st.get("spy_day"), bought,
                    {x: v[0] for x, v in t.__dict__.setdefault("_so_quotes", {}).items()}, known=st.setdefault("betas", {}))


def _buying_over(t, st) -> None:
    """(r166, RULES.md E6) The first look from 15:57:00 on (12:57:00 on a 13:00 close): no buy order any more today."""
    from .common import log
    if st.get("order"):
        _picks_done(t, st)
    else:
        st["done"] = True
        if st.get("waiting"):
            log("selloff_missed", **st["waiting"], effect="no sell-off buys today: the quotes never covered the list")
    st.pop("open_buys", None)
    t._save()


def reopen(st: dict) -> None:
    """(r165, RULES.md B6) `pause` cancelled a buy after the fifth order was out: its place is free, the ranking stays the same.
    (r166, RULES.md O2) The same for a buy that was answered and then listed as rejected."""
    if st.get("done") and st.get("open_buys"):
        st.update(st.pop("open_buys"), done=False)
