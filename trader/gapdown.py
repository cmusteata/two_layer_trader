"""(r99) Market gap-down setup - the only entry since r99 (regular hours only).

On a day the market (SPY) opens <= SPY_GAP_MAX vs the previous close, buy at the open the N_PICKS most volatile
stocks (20-day average daily range >= MIN_RANGE_PCT, from the S&P 1500 list in sp1500.json) that gapped down
<= STOCK_GAP_MAX; sell them at SELL_HM. No stop except an emergency stop (EMERG_PCT): in the tests stops cut
the edge (gap-downs dip first, then recover).

Evidence (data/research/daytest.py, 2 years of hourly bars, S&P 1500 only, counted per day, after costs):
86 market gap-down days, +1.37%/day (median +1.03%), 59% winning days, t=2.3, both halves positive; SPY on the
same days -0.03%; volatile stocks that did NOT gap down +0.30% (control). SPY <= -1%: 32 days, +2.2..2.5%/day.
Caveats: survivorship (today's index members), many variants tried, single days -13%."""
from __future__ import annotations

import json
import math
from pathlib import Path

SPY_GAP_MAX = -0.5           # % vs previous close: the market must open at least this far down
STOCK_GAP_MAX = -2.0         # % vs previous close for a stock to qualify
N_PICKS = 3                  # stocks bought per signal day (equal size)
MIN_RANGE_PCT = 4.0          # 20-day average (high-low)/close, in %
ENTRY_FROM, ENTRY_UNTIL = 9 * 60 + 30, 9 * 60 + 36   # buy window 9:30-9:35 (timing check: 9:40+ was 0.4-1.3% worse)
SELL_HM = 15 * 60 + 55       # sell everything bought under this setup
EMERG_PCT = 10.0             # emergency stop only (bad news), % under the entry
SPREAD_CAP = 0.006           # skip a stock whose quoted spread is wider than 0.6% at the open
PREP_FROM = 8 * 60           # volatility list built once per day from 8:00 (before the open)
LIST_MAX = 200               # most volatile stocks kept (quoted at the open)

POOL_FILE = Path(__file__).with_name("sp1500.json")


def pool() -> list[str]:
    return json.loads(POOL_FILE.read_text())


def avg_range_pct(rows: list) -> float | None:
    """20-day average (high-low)/close in %, from daily rows (o, h, l, c, v), oldest first; today excluded by
    the caller."""
    w = [r for r in rows[-20:] if r[3]]
    if len(w) < 15:
        return None
    return sum((r[1] - r[2]) / r[3] for r in w) / len(w) * 100


def volatile(ranges: dict, min_range: float = MIN_RANGE_PCT, limit: int = LIST_MAX) -> list[str]:
    """Stocks with an average daily range >= min_range, most volatile first."""
    ok = [(s, r) for s, r in ranges.items() if r is not None and not math.isnan(r) and r >= min_range]
    return [s for s, _ in sorted(ok, key=lambda x: -x[1])][:limit]


def gap_pct(px, prev) -> float | None:
    return (px / prev - 1) * 100 if px and prev else None


def market_ok(spy_gap: float | None) -> bool:
    return spy_gap is not None and spy_gap <= SPY_GAP_MAX


def picks(gaps: dict, ranges: dict, n: int = N_PICKS, stock_max: float = STOCK_GAP_MAX) -> list[str]:
    """The n most volatile stocks that gapped down <= stock_max (gaps in %)."""
    c = [s for s, g in gaps.items() if g is not None and g <= stock_max and (ranges.get(s) or 0) >= MIN_RANGE_PCT]
    return sorted(c, key=lambda s: -(ranges.get(s) or 0))[:n]


def exit_reason(entry: float, px: float, now_hm: int) -> str | None:
    if px <= entry * (1 - EMERG_PCT / 100):
        return f"emergency stop: {(px / entry - 1) * 100:+.2f}% (gap-down day trade)"
    if now_hm >= SELL_HM:
        return f"time: gap-down day trade sold at {SELL_HM // 60}:{SELL_HM % 60:02d} ({(px / entry - 1) * 100:+.2f}%)"
    return None


def yahoo_ranges(symbols: list) -> dict:
    """Live default: 20-day average range for each symbol from one batched Yahoo daily download."""
    import yfinance as yf
    from .universe import quiet
    import datetime as dt
    from zoneinfo import ZoneInfo
    today = dt.datetime.now(ZoneInfo("America/New_York")).date()
    out = {}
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
                d = df[s].dropna(subset=["High", "Low", "Close"])
                d = d[[t.date() < today for t in d.index]]          # completed days only
                rows = [(o, h, l, c, v) for o, h, l, c, v in zip(d.Open, d.High, d.Low, d.Close, d.Volume)]
                out[s] = avg_range_pct(rows)
            except Exception:
                continue
    return out
