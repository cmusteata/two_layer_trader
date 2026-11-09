"""Intraday entry strategy (the file the evolution loop improves).

Rules for this file: only `import math` is allowed; it must define signals(bars). It decides only
WHERE to enter and where the stop/target go. Position size, risk limits, breakeven, partial profit,
trailing stop and end-of-day exit are handled by the trader's code and can't be changed here.

bars: list of (open, high, low, close, volume, day) 5-minute bars, oldest first; `day` changes at
each new trading day. Return a list of (i, stop_distance, target_r): enter at the open of bar i+1,
stop at entry - stop_distance, take-profit at entry + target_r * stop_distance.
"""
import math

PARAMS = {
    "atr_n": 14,           # bars for average range
    "stop_atr": 1.5,       # stop distance in average ranges
    "target_r": 2.0,       # take-profit in multiples of the risk
    "vol_n": 20,           # bars for average volume
    "vol_mult": 1.3,       # bounce bar volume must be this x average (buyers stepping in)
    "skip_first": 3,       # ignore the first 15 minutes of each day
    "last_entry": 70,      # no entries after bar 70 of the day (~3:20 pm), leaving time to work
}


def signals(bars):
    p = PARAMS
    out = []
    day, start, pv, vv = None, 0, 0.0, 0.0
    trs, vols = [], []
    for i, (o, h, l, c, v, d) in enumerate(bars):
        prev_c = bars[i - 1][3] if i else c
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
        vols.append(v)
        if d != day:                               # new day: reset VWAP
            day, start, pv, vv = d, i, 0.0, 0.0
        typical = (h + l + c) / 3
        pv += typical * v
        vv += v
        if vv <= 0 or i < max(p["atr_n"], p["vol_n"]):
            continue
        vwap = pv / vv
        k = i - start                              # bar number within the day
        if k < p["skip_first"] or k > p["last_entry"]:
            continue
        atr = sum(trs[-p["atr_n"]:]) / p["atr_n"]
        avg_vol = sum(vols[-p["vol_n"] - 1:-1]) / p["vol_n"]
        day_open = bars[start][0]
        # Uptrend day (above VWAP and the open), a dip to VWAP that bounces on above-average volume.
        if c > vwap and c > day_open and l <= vwap * 1.001 and c > o and avg_vol > 0 \
                and v >= p["vol_mult"] * avg_vol and atr > 0:
            out.append((i, p["stop_atr"] * atr, p["target_r"]))
    return out
