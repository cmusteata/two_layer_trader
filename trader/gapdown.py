"""(r99) Market gap-down setup - the only entry since r99 (regular hours only).

On a day the market (SPY) opens <= SPY_GAP_MAX vs the previous close, buy at the open the N_PICKS most volatile
stocks (20-day average daily range >= MIN_RANGE_PCT, from the S&P 1500 list in sp1500.json) that gapped down
<= STOCK_GAP_MAX; sell them at SELL_HM. No stop except an emergency stop (EMERG_PCT): in the tests stops cut
the edge (gap-downs dip first, then recover).

Evidence (data/research/daytest.py, 2 years of hourly bars, S&P 1500 only, counted per day, after costs):
86 market gap-down days, +1.37%/day (median +1.03%), 59% winning days, t=2.3, both halves positive; SPY on the
same days -0.03%; volatile stocks that did NOT gap down +0.30% (control). SPY <= -1%: 32 days, +2.2..2.5%/day.
Caveats: survivorship (today's index members), many variants tried, single days -13%.
(r103) Stock gap <= -3% instead of -2%: 85 days +1.68%/day (median +1.32%, 62% winning, t=2.8, halves +1.57/+1.78);
the whole range -2.5..-4% beats -2% (+1.49..+1.57%) in both halves. A per-stock "own past record" filter was
not robust (+1.58% or +1.00% depending on definition) and is not used.
(r110, user's choice) Entry '1% under the 9:30 price or at 9:35, whichever first' instead of buying at 9:30:
15 days of 1-minute bars +0.50..0.59%/day for the 3 picks (t=3.4..4.2); 27 signal days of 5-minute bars +0.19%/day
(t=1.1, both halves +). Best cell of both grids, but unproven on signal days alone (data/research/review/drop_or_time.out)."""
from __future__ import annotations

import json
import math
from pathlib import Path

SPY_GAP_MAX = -0.5           # % vs previous close: the market must open at least this far down
STOCK_GAP_MAX = -3.0         # % vs previous close for a stock to qualify (r103: was -2; -2.5..-4 all better)
N_PICKS = 3                  # stocks bought per signal day (equal size)
MIN_RANGE_PCT = 4.0          # 20-day average (high-low)/close, in %
ENTRY_FROM, ENTRY_UNTIL = 9 * 60 + 30, 9 * 60 + 39   # buy window 9:30-9:38 (timing check: 9:40+ was 0.4-1.3% worse)
DIP_PCT = 1.0                # (r110) a pick is bought once it trades this far under its 9:30 price ...
BUY_AT_HM = 9 * 60 + 35      # ... or at this time, whichever comes first (retries until ENTRY_UNTIL)
SELL_HM = 15 * 60 + 55       # sell everything bought under this setup (close clock: 12:55 on early closes, r102)
EMERG_PCT = 10.0             # emergency stop only (bad news), % under the entry
SPREAD_CAP = 0.006           # skip a stock whose quoted spread is wider than 0.6% at the open
PREP_FROM = 8 * 60           # volatility list built once per day from 8:00 (before the open)
LIST_MAX = 200               # most volatile stocks kept (quoted at the open)

POOL_FILE = Path(__file__).with_name("sp1500.json")          # shipped list (2026-11-12)
POOL_MIN = 1400                  # a fetched list smaller than this is rejected (page layout changed, partial read)
POOL_REFRESH_HM = 16 * 60 + 30   # (r100) refreshed once a day after the close
WIKI = ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
        "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
        "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies")


def live_pool_file() -> Path:
    from .common import DATA
    return DATA.parent / "sp1500.json"


def pool() -> list[str]:
    """(r100) The refreshed list (data/sp1500.json) if present and valid, else the shipped one."""
    try:
        d = json.loads(live_pool_file().read_text())
        if isinstance(d, dict) and len(d.get("symbols") or []) >= POOL_MIN:
            return d["symbols"]
    except (OSError, ValueError):
        pass
    return json.loads(POOL_FILE.read_text())


def wikipedia_pool() -> list[str]:
    """S&P 500 + 400 + 600 members from Wikipedia (free, a few seconds, no Claude)."""
    import io
    import urllib.request
    import pandas as pd
    out = set()
    for u in WIKI:
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (trader index list)"})
        html = urllib.request.urlopen(req, timeout=30).read().decode()
        for t in pd.read_html(io.StringIO(html)):
            for c in t.columns:
                if str(c).lower() in ("symbol", "ticker", "ticker symbol"):
                    out |= {str(x).replace(".", "-") for x in t[c] if str(x).isascii() and 0 < len(str(x)) <= 6}
    return sorted(out)


def refresh_pool(fetch=None, today: str = "") -> tuple[bool, str]:
    """(r100) Re-read the index lists; keep the old list if the new one looks wrong. Returns (changed, summary)."""
    from .common import write_json
    old = pool()
    try:
        new = sorted(set((fetch or wikipedia_pool)()))
    except Exception as e:
        return False, f"index list not refreshed ({repr(e)[:100]}); keeping {len(old)} stocks"
    if len(new) < POOL_MIN:
        return False, f"index list not refreshed (only {len(new)} symbols read); keeping {len(old)} stocks"
    added, dropped = sorted(set(new) - set(old)), sorted(set(old) - set(new))
    write_json(live_pool_file(), {"symbols": new, "updated": today, "added": added[:50], "dropped": dropped[:50]})
    return bool(added or dropped), f"{len(new)} stocks; added {len(added)} {added[:8]}, dropped {len(dropped)} {dropped[:8]}"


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


def entry_due(ref: float, px: float, now_hm: int) -> str | None:
    """(r110) Why a pick is bought now: it dipped DIP_PCT under its 9:30 price, or the cut-off time came."""
    if ref and px <= ref * (1 - DIP_PCT / 100):
        return f"bought on a {(px / ref - 1) * 100:+.2f}% dip"
    if now_hm >= BUY_AT_HM:
        return f"bought at the {BUY_AT_HM // 60}:{BUY_AT_HM % 60:02d} cut-off ({(px / ref - 1) * 100:+.2f}% vs 9:30)" if ref else "bought at the cut-off"
    return None


def exit_reason(entry: float, px: float, now_hm: int) -> str | None:
    if px <= entry * (1 - EMERG_PCT / 100):
        return f"emergency stop: {(px / entry - 1) * 100:+.2f}% (gap-down day trade)"
    if now_hm >= SELL_HM:
        return f"time: gap-down day trade sold 5 min before the close ({(px / entry - 1) * 100:+.2f}%)"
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
