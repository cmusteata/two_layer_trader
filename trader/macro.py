"""Macro risk appetite (r69): what the bellwethers say about the day, also before the open.

Instruments (change vs the previous session's close; premarket uses the live extended-hours price):
  SPY, QQQ, IWM            broad market, tech, small caps
  RSP - SPY                equal-weight vs cap-weight: breadth under the surface
  HYG                      high-yield credit: investors' risk appetite
  XLY - XLP                consumer discretionary vs staples: consumer risk appetite
  IEF (7-10y), SHY (1-3y)  10Y / 2Y Treasury proxies (falling price = rising yield); IEF - SHY: the curve
  TLT                      long bonds (recorded)
  VIX                      volatility index (Robinhood index quote; previous close from daily bars)
  BTC                      bitcoin (crypto quote, vs the day's open); IBIT recorded too
  USO                      crude oil proxy for CL (recorded; it did not separate up and down days)
On 11-06 / 11-09 (up days) and 11-10 (down day) the 9:25 premarket reading already separated the days:
SPY/QQQ/IWM, HYG and XLY-XLP agreed with the day; a 0.7% drop in IEF (10Y yield spike) came with the
down day; bitcoin and oil did not separate them. Three days are not proof: the score is one input to the
day type (with breadth and SPY) and every shadow trade records it, so its value is measured over time.
"""
from __future__ import annotations

ETFS = ["SPY", "QQQ", "IWM", "RSP", "HYG", "TLT", "IEF", "SHY", "USO", "IBIT", "XLY", "XLP"]


# (r82) the 7 largest stocks move the indexes on their own (e.g. NVDA on news after 18:00 on 11-11): their own
# score, tracked next to the macro score (recorded and compared by context; not yet used in decisions)
MAG7 = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA"]
MAG7_VOTE_PCT = 0.3              # a name up/down more than this on the day votes risk-on/off
MAG7_SHOCK_PCT = 1.5             # a name moving this much within MAG7_SHOCK_MIN = a news shock
MAG7_SHOCK_MIN = 15


def mag7_score(ch: dict) -> tuple[float | None, dict]:
    """(r82) MAG7 score in [-1, +1]: the average vote of the 7 names (+1 up > 0.3%, -1 down > 0.3%, 0 flat),
    flat names included, so 7 of 7 up = +1. None if fewer than 4 are priced."""
    votes = {s: (1 if ch[s] > MAG7_VOTE_PCT else -1 if ch[s] < -MAG7_VOTE_PCT else 0) for s in MAG7 if s in ch}
    if len(votes) < 4:
        return None, votes
    return round(sum(votes.values()) / len(votes), 2), votes


def mag7_shocks(hist: list, t: float, ch: dict) -> list:
    """(r82) Names whose day change moved >= MAG7_SHOCK_PCT points since a reading within the last
    MAG7_SHOCK_MIN minutes. `hist` = [(t, {sym: change}), ...], oldest first (updated here)."""
    hist[:] = [h for h in hist if t - h[0] <= MAG7_SHOCK_MIN * 60]
    out = []
    for s in MAG7:
        if s not in ch:
            continue
        old = [h[1][s] for h in hist if s in h[1]]
        if old:
            move = ch[s] - max(old, key=lambda v: abs(ch[s] - v))
            if abs(move) >= MAG7_SHOCK_PCT:
                out.append((s, round(move, 2), round(ch[s], 2)))
    hist.append((t, {s: ch[s] for s in MAG7 if s in ch}))
    return out


def mag7_report(ch: dict, *, prices: dict | None = None, macro: float | None = None, shocks: list | None = None,
                history: list | None = None, session: str | None = None) -> list[str]:
    """(r83) `python -m trader mag7`: each of the 7 names (price, day change, vote), the MAG7 score next to the
    macro score, today's news shocks and logged MAG7 readings."""
    sc, votes = mag7_score(ch)
    lines = [f"Session now: {session or 'closed'}", ""]
    if not votes:
        return lines + ["No MAG7 prices available (Robinhood returned none)."]
    mark = {1: "up  ", -1: "down", 0: "flat"}
    lines.append(f"{'Stock':<6} {'Price':>10} {'Day':>8}  Vote")
    for s in sorted(votes, key=lambda s: -ch[s]):
        px = (prices or {}).get(s)
        lines.append(f"{s:<6} {('$' + format(px, ',.2f')) if px else 'n/a':>10} {ch[s]:>+7.2f}%  {mark[votes[s]]}")
    for s in MAG7:
        if s not in votes:
            lines.append(f"{s:<6} {'n/a':>10}")
    up = sum(v > 0 for v in votes.values())
    down = sum(v < 0 for v in votes.values())
    avg = sum(ch[s] for s in votes) / len(votes)
    lines.append("")
    lines.append(f"MAG7 score: {sc:+.2f}   ({up} up, {down} down, {len(votes) - up - down} flat; "
                 f"vote = day change beyond +/-{MAG7_VOTE_PCT}%; average day change {avg:+.2f}%)"
                 if sc is not None else f"MAG7 score: unknown (only {len(votes)} priced; 4 needed)")
    if macro is not None:
        agree = "agree" if sc is not None and (sc > 0) == (macro > 0) and sc != 0 and macro != 0 else "disagree or flat"
        lines.append(f"Macro score: {macro:+.2f}  ->  MAG7 and macro {agree}")
    lines.append(f"News shocks today (a name moving >= {MAG7_SHOCK_PCT} points within {MAG7_SHOCK_MIN} min):")
    lines += [f"  {t}  {s} {m:+.2f} points (day {d:+.2f}%)" for t, s, m, d in (shocks or [])] or ["  none"]
    if history:
        lines.append("Today's MAG7 readings (logged with macro): "
                     + ", ".join(f"{t} {v:+.2f}" for t, v in history[-12:] if v is not None))
    lines.append("")
    lines.append("How the trader uses it (r82): recorded next to macro on every reading, day type, opening tier, "
                 "6 pm reopen and shadow trade; not used in decisions yet (compared by context first).")
    return lines


MAX_AGE_SECONDS = 600            # (r86) a macro quote older than this is left out (HYG 11-11 20:30: 30 min old, -3.2%)
MAX_SPREAD_PCT = 0.5             # ... and one whose bid/ask spread is wider than this
SKIPPED: list = []               # instruments left out of the last reading, and why


def changes(broker, session: str | None = "auto") -> dict:
    """% change vs the previous close for every macro instrument the broker can price. (r86) Stale quotes
    (> 10 min), wide spreads (> 0.5%) and VIX outside regular hours (the index stops updating at 16:15)
    are left out, so a dead overnight print or a frozen VIX can't cast a vote."""
    from .common import current_session
    if session == "auto":
        session = current_session()
    SKIPPED.clear()
    out = {}
    try:
        q = broker.quotes(ETFS + MAG7) or {}           # one request (r82: MAG7 too)
    except Exception:
        q = {}
    info = getattr(broker, "quote_info", {}) or {}
    pcf = getattr(broker, "prev_close", None)
    for s in ETFS + MAG7:
        qi = info.get(s) or {}
        px = qi.get("price") or q.get(s)
        pc = qi.get("prev_close") or (pcf(s) if pcf else None)
        age, bid, ask = qi.get("age_seconds"), qi.get("bid"), qi.get("ask")
        if age is not None and age > MAX_AGE_SECONDS:
            SKIPPED.append(f"{s} (quote {age / 60:.0f} min old)")
            continue
        if bid and ask and px and (ask - bid) / px * 100 > MAX_SPREAD_PCT:
            SKIPPED.append(f"{s} (spread {(ask - bid) / px * 100:.1f}%)")
            continue
        if px and pc:
            out[s] = (px / pc - 1) * 100
    for name, fn in (("VIX", "index_change"), ("BTC", "crypto_change")):
        if name == "VIX" and session != "regular":
            SKIPPED.append("VIX (index only updates in regular hours)")
            continue
        f = getattr(broker, fn, None)
        if f:
            try:
                v = f("VIX" if name == "VIX" else "BTC-USD")
                if v is not None:
                    out[name] = v
            except Exception:
                pass
    return out


def score(ch: dict) -> tuple[float | None, dict]:
    """Risk-appetite score in [-1, +1] from votes (+1 risk-on, -1 risk-off, 0 no signal). None if fewer
    than 3 instruments are known."""
    votes = {}
    sign = lambda x, th: (1 if x > th else -1 if x < -th else 0)
    for s in ("SPY", "QQQ", "IWM"):
        if s in ch:
            votes[s] = sign(ch[s], 0.1)
    if "HYG" in ch:
        votes["credit (HYG)"] = sign(ch["HYG"], 0.1)
    if "XLY" in ch and "XLP" in ch:
        votes["consumer (XLY-XLP)"] = sign(ch["XLY"] - ch["XLP"], 0.2)
    if "RSP" in ch and "SPY" in ch:
        votes["breadth (RSP-SPY)"] = sign(ch["RSP"] - ch["SPY"], 0.2)
    if "IEF" in ch:
        votes["10Y yield (IEF)"] = -1 if ch["IEF"] <= -0.3 else 1 if ch["IEF"] >= 0.3 else 0
    if "VIX" in ch:
        votes["VIX"] = -1 if ch["VIX"] >= 3 else 1 if ch["VIX"] <= -3 else 0
    if "BTC" in ch:
        votes["bitcoin"] = sign(ch["BTC"], 1.0)
    if len(votes) < 3:
        return None, votes
    active = [v for v in votes.values() if v]
    return (round(sum(active) / len(active), 2) if active else 0.0), votes


def side(sc: float | None) -> str:
    return "unknown" if sc is None else "risk-on" if sc >= 0.3 else "risk-off" if sc <= -0.3 else "mixed"


def describe(ch: dict) -> str:
    keys = ["SPY", "QQQ", "IWM", "HYG", "IEF", "SHY", "TLT", "VIX", "BTC", "USO"]
    parts = [f"{k} {ch[k]:+.2f}%" for k in keys if k in ch]
    if "XLY" in ch and "XLP" in ch:
        parts.append(f"XLY-XLP {ch['XLY'] - ch['XLP']:+.2f}")
    if "RSP" in ch and "SPY" in ch:
        parts.append(f"RSP-SPY {ch['RSP'] - ch['SPY']:+.2f}")
    if "IEF" in ch and "SHY" in ch:
        parts.append(f"curve IEF-SHY {ch['IEF'] - ch['SHY']:+.2f}")
    return ", ".join(parts)


VOTE_RULES = {
    "SPY": "S&P 500 up/down > 0.1%", "QQQ": "Nasdaq 100 up/down > 0.1%", "IWM": "small caps up/down > 0.1%",
    "credit (HYG)": "junk bonds up/down > 0.1% (risk appetite)",
    "consumer (XLY-XLP)": "discretionary vs staples > 0.2 pt",
    "breadth (RSP-SPY)": "equal-weight vs S&P > 0.2 pt",
    "10Y yield (IEF)": "IEF -0.3% = yield spike (risk-off), +0.3% = yields falling",
    "VIX": "VIX +3% = fear (risk-off), -3% = calm", "bitcoin": "bitcoin up/down > 1%",
}


def report(ch: dict, *, breadth: float | None = None, spy_pct: float | None = None,
           daytype: str | None = None, history: list | None = None, session: str | None = None) -> list[str]:
    """(r73) Plain-words macro reading for `python -m trader macro`: each instrument and its vote, the
    score, what it means for the day type (playbook.classify), and today's earlier readings."""
    from . import playbook as PB
    sc, votes = score(ch)
    lines = [f"Session now: {session or 'closed'}"]
    if not ch:
        return lines + ["No macro prices available (Robinhood returned none)."]
    lines.append("")
    lines.append(f"{'Indicator':<20} {'Change':>8}  Vote      Rule")
    mark = {1: "risk-on ", -1: "risk-off", 0: "neutral "}
    vals = {"SPY": ch.get("SPY"), "QQQ": ch.get("QQQ"), "IWM": ch.get("IWM"), "credit (HYG)": ch.get("HYG"),
            "consumer (XLY-XLP)": (ch["XLY"] - ch["XLP"]) if "XLY" in ch and "XLP" in ch else None,
            "breadth (RSP-SPY)": (ch["RSP"] - ch["SPY"]) if "RSP" in ch and "SPY" in ch else None,
            "10Y yield (IEF)": ch.get("IEF"), "VIX": ch.get("VIX"), "bitcoin": ch.get("BTC")}
    for k, rule in VOTE_RULES.items():
        v = vals.get(k)
        if v is None:
            lines.append(f"{k:<20} {'n/a':>8}  -         {rule}")
        else:
            lines.append(f"{k:<20} {v:>+7.2f}%  {mark[votes.get(k, 0)]}  {rule}")
    info = [f"{k} {ch[k]:+.2f}%" for k in ("SHY", "TLT", "USO", "IBIT") if k in ch]
    if "IEF" in ch and "SHY" in ch:
        info.append(f"curve IEF-SHY {ch['IEF'] - ch['SHY']:+.2f}")
    if info:
        lines.append(f"{'recorded only':<20} {', '.join(info)}")
    on = sum(1 for v in votes.values() if v > 0)
    off = sum(1 for v in votes.values() if v < 0)
    lines.append("")
    if sc is None:
        lines.append(f"Score: unknown (only {len(votes)} indicators priced; 3 needed)")
    else:
        lines.append(f"Score: {sc:+.2f}  ->  {side(sc).upper()}   ({on} risk-on, {off} risk-off, "
                     f"{len(votes) - on - off} neutral; score = average of the non-neutral votes)")
    if SKIPPED:
        lines.append(f"Left out of this reading (r86): {', '.join(SKIPPED)}")
    if sc is not None and len(votes) < 6:
        lines.append(f"Few instruments priced ({len(votes)}): the score rests on {len(votes)} votes; treat it as a rough read")
    m7, m7v = mag7_score(ch)
    if m7v:
        lines.append("MAG7 (own score, r82): " + ", ".join(f"{s} {ch[s]:+.2f}%" for s in MAG7 if s in ch)
                     + (f"  ->  {m7:+.2f}" if m7 is not None else "  ->  unknown"))
    alone = PB.classify(None, None, sc)
    lines.append(f"Macro alone points to: {alone.upper()} day"
                 + ("" if alone != "neutral" else f" (needs a score >= +{PB.MACRO_STRONG} or <= -{PB.MACRO_STRONG} to decide)"))
    if breadth is not None or spy_pct is not None:
        r = PB.classify(breadth, spy_pct, sc)
        b = f"breadth {breadth:.0%}" if breadth is not None else "breadth n/a"
        s = f"SPY {spy_pct:+.2f}%" if spy_pct is not None else "SPY n/a"
        lines.append(f"With {b} and {s}: this reading = {r.upper()} day")
    if daytype:
        lines.append(f"Trader's current day type: {daytype.upper()} -> regular hours {PB.mode('regular', daytype)} mode"
                     f" (up to {PB.MAX_POSITIONS[PB.mode('regular', daytype)]} positions); extended hours defensive")
    if history:
        lines.append("")
        lines.append("Today's readings logged by the trader (every 30 min and on a change of side):")
        for t, s_, sd in history[-12:]:
            lines.append(f"  {t}  {('%+.2f' % s_) if s_ is not None else '  n/a'}  {sd}")
    lines.append("")
    lines.append("How the trader uses it (every 5 min): macro <= -0.5 makes a DOWN day; >= +0.5 with breadth >= 45% "
                 "an UP day; in early premarket (no breadth) a strong score decides alone. 2 agreeing readings change the day type.")
    return lines
