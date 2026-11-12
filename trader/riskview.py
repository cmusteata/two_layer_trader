"""Session-aware risk view (r89): the right indicators at the right time of day, and only those.

`python -m trader macro` used to print every indicator at every hour, including ones that are frozen,
closed or meaningless at that time (VIX at night, Asia at noon, credit spreads at 3 am). This picks the
phase of the day and shows a one-line verdict, the few inputs that matter now, anything unusual, and
what the trader is doing about it. `macro --all` still prints the full detail.
"""
from __future__ import annotations

PHASES = [  # (name, from hm, to hm, title, what matters)
    ("overnight", 20 * 60, 4 * 60, "OVERNIGHT 20:00-04:00",
     "index futures and live index ETFs vs the 16:00 close, Asia, yen, volatility (VIXY), bitcoin"),
    ("premarket", 4 * 60, 9 * 60 + 30, "PREMARKET 04:00-09:30",
     "futures and index ETFs vs the 16:00 close, Europe (from 03:00), volatility, bonds; 9:00-9:29 sets the opening"),
    ("opening", 9 * 60 + 30, 10 * 60 + 30, "OPENING 09:30-10:30",
     "full macro (credit, VIX, consumer, breadth, 10Y), how many stocks are up, the opening rule for today"),
    ("regular", 10 * 60 + 30, 16 * 60, "REGULAR HOURS 10:30-16:00",
     "macro and breadth for the trend, QQQ vs its day high (rollover), the MAG7"),
    ("afterhours", 16 * 60, 20 * 60, "AFTER HOURS 16:00-20:00",
     "index ETFs vs the 16:00 close, earnings movers (MAG7), volatility; 18:00 futures reopen"),
]
ROWS = {  # overnight-reading inputs worth showing per phase
    "overnight": ["ES", "NQ", "RTY", "SPY", "QQQ", "IWM", "EWJ", "EWY", "FXI", "NIKKEI", "HANGSENG", "USDJPY",
                  "VIXY", "BTC"],
    "premarket": ["ES", "NQ", "RTY", "SPY", "QQQ", "IWM", "VGK", "EWJ", "FXI", "VIXY", "TLT", "GLD", "USDJPY"],
    "afterhours": ["SPY", "QQQ", "IWM", "ES", "NQ", "VIXY", "TLT", "GLD", "BTC"],
}
MACRO_ROWS = {  # regular macro indicators worth showing per phase (VOTE_RULES keys)
    "opening": ["SPY", "QQQ", "IWM", "credit (HYG)", "consumer (XLY-XLP)", "breadth (RSP-SPY)", "10Y yield (IEF)",
                "VIX"],
    "regular": ["SPY", "QQQ", "IWM", "credit (HYG)", "VIX"],
}
MAG7_MOVER_PCT = 2.0


def phase_of(hm: int) -> str:
    for name, a, b, _, _ in PHASES:
        if (a <= hm < b) if a < b else (hm >= a or hm < b):
            return name
    return "regular"


def _side(sc):
    return "unknown" if sc is None else "RISK-ON" if sc >= 0.3 else "RISK-OFF" if sc <= -0.3 else "MIXED"


def render(hm: int, *, macro_ch: dict | None = None, on: dict | None = None, state: dict | None = None,
           breadth: float | None = None, running: bool = True) -> list[str]:
    """The view for the current phase. Pure: all data is passed in (testable)."""
    from . import macro as MC
    ph = phase_of(hm)
    title, matters = next((t, m) for n, _, _, t, m in PHASES if n == ph)
    st = state or {}
    ch = macro_ch or {}
    lines = [f"{title}  -  what matters now: {matters}", ""]
    mark = {1: "risk-on ", -1: "risk-off", 0: "neutral "}
    if ph in ROWS:
        sc = (on or {}).get("score")
        votes, och = (on or {}).get("votes") or {}, (on or {}).get("ch") or {}
        on_n = sum(v > 0 for v in votes.values())
        off_n = sum(v < 0 for v in votes.values())
        ag = {True: "live ETFs and futures agree", False: "live ETFs and futures DISAGREE (treat as unclear)",
              None: "no futures cross-check"}[(on or {}).get("agree")]
        lines.append(f"Verdict: {_side(sc)}" + (f" ({sc:+.2f}; {on_n} risk-on, {off_n} risk-off of {len(votes)} inputs; {ag})"
                                                 if sc is not None else " (too few fresh inputs)"))
        lines.append("")
        lines.append(f"{'Input':<9} {'Since 16:00':>11}  Vote")
        for k in ROWS[ph]:
            if k in och:
                lines.append(f"{k:<9} {och[k]:>+10.2f}%  {mark.get(votes.get(k), 'recorded')}")
        if (on or {}).get("left_out"):
            lines.append(f"Not fresh, left out: {', '.join(x.split(' (')[0] for x in on['left_out'])}")
    else:
        sc, votes = MC.score(ch)
        lines.append(f"Verdict: {_side(sc)}" + (f" ({sc:+.2f})" if sc is not None else "")
                     + (f"; {breadth:.0%} of watched stocks up" if breadth is not None else ""))
        lines.append("")
        vals = {"SPY": ch.get("SPY"), "QQQ": ch.get("QQQ"), "IWM": ch.get("IWM"), "credit (HYG)": ch.get("HYG"),
                "consumer (XLY-XLP)": (ch["XLY"] - ch["XLP"]) if "XLY" in ch and "XLP" in ch else None,
                "breadth (RSP-SPY)": (ch["RSP"] - ch["SPY"]) if "RSP" in ch and "SPY" in ch else None,
                "10Y yield (IEF)": ch.get("IEF"), "VIX": ch.get("VIX")}
        lines.append(f"{'Indicator':<19} {'Day':>8}  Vote")
        for k in MACRO_ROWS[ph]:
            if vals.get(k) is not None:
                lines.append(f"{k:<19} {vals[k]:>+7.2f}%  {mark[votes.get(k, 0)]}")
    # anything unusual: big MAG7 movers, today's shocks
    m7 = {s: ch[s] for s in MC.MAG7 if s in ch}
    movers = [f"{s} {v:+.1f}%" for s, v in sorted(m7.items(), key=lambda kv: -abs(kv[1])) if abs(v) >= MAG7_MOVER_PCT]
    m7s, _ = MC.mag7_score(ch)
    if m7s is not None:
        lines.append("")
        lines.append(f"MAG7: {m7s:+.2f}" + (f"  (big movers: {', '.join(movers)})" if movers else "  (no big movers)"))
    # what the trader is doing about it
    lines.append("")
    if not running:
        lines.append("Trader: not running")
        return lines
    dtp = (st.get("daytype") or {}).get("type")
    doing = [f"day type {dtp.upper()}" if dtp else "day type not set yet"]
    if ph in ("opening",):
        tier = (st.get("open_tier") or {}).get("tier")
        if tier:
            doing.append({"strong": "opening rule STRONG: buying the opening dip",
                          "riskoff": "opening rule RISK-OFF: no opening setups, waiting for QQQ to stabilize",
                          "normal": "opening rule NORMAL: 15-min range breakouts"}[tier])
    if ph == "premarket" and hm >= 9 * 60:
        pm = (st.get("open_macro") or {}).get("pm")
        if pm is not None:
            doing.append(f"opening anchor {pm:+.2f} (strong at >= +0.60, risk-off at <= -0.50)")
    if ph in ("opening", "regular") and (st.get("roll") or {}).get("on"):
        doing.append("ROLLOVER: QQQ off its high, winners on a tight trail, new entries take quick exits")
    if ph in ("afterhours", "overnight") and (st.get("reopen") or {}).get("state") == "dip":
        doing.append("18:00 reopen dip: new buys wait for QQQ to reclaim its 17:55 price")
    stb = st.get("stable") or {}
    if ph in ("opening", "regular") and (st.get("open_tier") or {}).get("tier") == "riskoff" and not stb.get("released"):
        doing.append("waiting for QQQ to hold 30 min above its low before buying")
    lines.append("Trader: " + "; ".join(doing))
    lines.append("(python -m trader macro --all shows every indicator)")
    return lines
