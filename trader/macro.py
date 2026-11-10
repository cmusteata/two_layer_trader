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


def changes(broker) -> dict:
    """% change vs the previous close for every macro instrument the broker can price."""
    out = {}
    try:
        q = broker.quotes(ETFS) or {}
    except Exception:
        q = {}
    info = getattr(broker, "quote_info", {}) or {}
    pcf = getattr(broker, "prev_close", None)
    for s in ETFS:
        px = (info.get(s) or {}).get("price") or q.get(s)        # macro readings may use a slightly old quote
        pc = (info.get(s) or {}).get("prev_close") or (pcf(s) if pcf else None)
        if px and pc:
            out[s] = (px / pc - 1) * 100
    for name, fn in (("VIX", "index_change"), ("BTC", "crypto_change")):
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
