"""(r101) Market sell-off reversal setup (multi-day; buys in regular hours only).

On a day SPY is down <= SPY_DAY_MAX vs the previous close near the close, buy at 15:50-15:57 the N_PICKS liquid
S&P 1500 stocks (20-day average dollar volume >= MIN_DOLLAR_VOL, price >= MIN_PRICE) with the biggest drop on the
day; sell them at the close HOLD_DAYS trading days later. Stop at -STOP_PCT (crash protection).

Evidence (data/research/edges.py, edges2.py; 3 years of daily bars, S&P 1500, per signal day, 0.2% costs):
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
BUY_FROM, BUY_UNTIL = 15 * 60 + 50, 15 * 60 + 58      # buy near the close (the backtest bought at the close)
HOLD_DAYS = 5                # trading days
EXT_DAYS = 10                # (r121) hold to day 10 if SPY is below its entry level on day 5
SELL_FROM = 15 * 60 + 50     # sold near the close of the last day
STOP_PCT = 20.0             # (r104, was 15) replay: none +2.68%, -20% +2.70% (worst day -11.6%), -15% +2.44%, -10% +2.00%
SPREAD_CAP = 0.006


def market_ok(spy_day: float | None) -> bool:
    return spy_day is not None and spy_day <= SPY_DAY_MAX


def picks(day_chg: dict, liquid, n: int = N_PICKS) -> list[str]:
    """The n liquid stocks with the biggest drop today (day_chg in %), worst first."""
    liq = set(liquid)
    c = [s for s, g in day_chg.items() if g is not None and s in liq]
    return sorted(c, key=lambda s: day_chg[s])[:n]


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


def exit_reason(entry: float, px: float, entry_ts: float, today: dt.date, now_hm: int,
                spy_now: float | None = None, spy_entry: float | None = None) -> str | None:
    if px <= entry * (1 - STOP_PCT / 100):
        return f"stop: {(px / entry - 1) * 100:+.2f}% (sell-off reversal, -{STOP_PCT:.0f}% limit)"
    n = days_held(entry_ts, today)
    if n >= HOLD_DAYS and now_hm >= SELL_FROM:
        if n < EXT_DAYS and extend(spy_now, spy_entry):
            return None
        return f"time: sell-off reversal held {n} trading days ({(px / entry - 1) * 100:+.2f}%)"
    return None


def entry_date(entry_ts: float) -> dt.date:
    return dt.datetime.fromtimestamp(entry_ts, NY).date()


def yahoo_spy_close(day: dt.date) -> float | None:
    """SPY's regular close on `day` (fallback spy_entry for positions bought before r121)."""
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


def run(t, session) -> None:
    """Entry step, called every loop by LearnTrader (t)."""
    from .common import log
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
        st.clear()
        st.update({"cycle": cyc, "liquid": liq, "done": False, "bought": []})
        log("selloff_list", stocks=len(liq), rule=f"bought at 15:50 only if SPY is down <= {SPY_DAY_MAX}% on the day")
        t._save()
    if session != "regular" or st.get("done") or not (BUY_FROM <= hm_c < BUY_UNTIL):
        return
    if st.get("cycle") != cyc or not st.get("liquid"):
        return
    q = t.broker.quotes(["SPY"]) or {}
    spy_day = GD.gap_pct(q.get("SPY"), t.broker.prev_close("SPY"))
    if spy_day is None:
        return
    if not market_ok(spy_day):
        log("selloff_no_signal", spy_day=round(spy_day, 2), needs=SPY_DAY_MAX, effect="no sell-off buys today")
        st["done"] = True
        t._save()
        return
    syms = st["liquid"]
    px = {}
    for k in range(0, len(syms), 50):
        px.update(t.broker.quotes(syms[k:k + 50]) or {})
    t._px = {**(getattr(t, "_px", {}) or {}), **px}
    chg = {s: GD.gap_pct(px.get(s), t.broker.prev_close(s)) for s in syms}
    order = picks(chg, syms, n=len(syms))
    bought = st.setdefault("bought", [])
    if not st.get("signal_logged"):
        log("selloff_signal", spy_day=round(spy_day, 2), first=[f"{s} {chg[s]:+.1f}%" for s in order[:8]])
        st["signal_logged"] = True
    for s in order:
        if len(bought) >= N_PICKS:
            break
        if s in bought:
            continue
        held = t.state["positions"].get(s)
        if held is not None:
            if held.get("ekind") == "gapdown" and held.get("filled") and not held.get("selling"):
                # (r109, user's idea) today's gap-down pick is also one of today's biggest losers: hand it over.
                # It is kept as a sell-off position (5 days from now, -20% stop from its real entry) instead of
                # being skipped here and sold at 15:55. Replay: +11.2% vs +1.6% for the next-ranked stock bought
                # instead (12 picks on 11 days, t=3.2, better on 11 of 12; data/research/review/handover.out).
                held.update({"ekind": EKIND, "policy": POLICY, "bought_at": held.get("at"), "at": t.clock(),
                             "kind": f"{held.get('kind')} -> handed over to sell-off (SPY {spy_day:+.2f}%: "
                                     f"{s} {chg[s]:+.2f}% today, hold {HOLD_DAYS} days)"})
                held["spy_entry"] = q.get("SPY")
                bought.append(s)
                log("handover", ticker=s, to=EKIND, day_pct=round(chg[s], 2), entry=held.get("entry"),
                    effect=f"kept {HOLD_DAYS} trading days as a sell-off pick; not sold at 15:55")
            continue                                   # otherwise held: take the next pick
        if t._buy_now(s, px[s], session, EKIND,
                      f"market sell-off day (SPY {spy_day:+.2f}%): {s} {chg[s]:+.2f}% today, hold {HOLD_DAYS} days",
                      None, SPREAD_CAP):
            if s in t.state["positions"]:
                t.state["positions"][s]["spy_entry"] = q.get("SPY")      # (r121) for the extended hold
            bought.append(s)
    if len(bought) >= N_PICKS or hm_c >= BUY_UNTIL - 1:
        st["done"] = True
    t._save()
