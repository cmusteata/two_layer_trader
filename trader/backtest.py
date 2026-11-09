"""Backtester and weekly self-tuning for the trade-management rules.

What it replays: hourly bars (2 years from Yahoo). A simple, fixed entry rule stands in for Claude
(buy a pullback to the short average in an uptrend, stop 2 ATR below, target 3R), because Claude's
news judgment can't be replayed. What it tunes: only how trades are managed after entry
(breakeven, partial profit, trailing stop). It never touches risk per trade or account limits.

Overfitting guard (walk-forward): settings are chosen on the older 70% of the data, then must
also beat the current settings on the newest 30%, which they never saw, before they're adopted.
Results are in R: 1R = the amount risked on a trade.
"""
from __future__ import annotations

import itertools
import math

from .common import DATA, log, now, read_json, write_json

TUNED_FILE = DATA / "tuned.json"
TUNABLE = {                       # allowed values; anything else is never adopted
    "breakeven_at_r": [0.5, 0.75, 1.0, 1.5, 99.0],     # 99 = never move to breakeven
    "partial_at_r": [0.5, 0.75, 1.0, 1.5, 2.0],
    "partial_fraction": [0.33, 0.5, 0.75],
    "trail_r": [0.5, 0.75, 1.0, 1.5, 2.0],
}
BASKET: list = []        # filled from today's dynamic universe (see basket()); no fixed list
BASKET_EXTRA: list = []


def basket(n: int = 8) -> list[str]:
    """Extra stocks for evolution/tuning data: the top of the latest dynamic universe."""
    from .universe import cached
    return cached()[:n]
MIN_TRADES = 30


# ---------------- data ----------------
NO_DATA_FILE = DATA.parent / "no_data_symbols.json"


def skipped_symbols(days: int = 7) -> set:
    """Symbols that returned no price history recently (renamed, delisted): skipped for a week."""
    import datetime as _dt
    d = read_json(NO_DATA_FILE) or {}
    cutoff = now() - _dt.timedelta(days=days)
    out = set()
    for sym, ts in d.items():
        try:
            if _dt.datetime.fromisoformat(ts) > cutoff:
                out.add(sym)
        except ValueError:
            pass
    return out


def _mark_no_data(symbol: str) -> None:
    d = read_json(NO_DATA_FILE) or {}
    if symbol not in d:
        log("symbol_no_data", ticker=symbol, effect="skipped for 7 days (renamed or delisted?)")
    d[symbol] = now().isoformat(timespec="minutes")
    write_json(NO_DATA_FILE, d)


def session_day(ts) -> str:
    """Day key for a bar: the date for regular hours (9:30-16:00 ET); premarket and after-hours bars
    get their own keys ('2026-11-05 pre' / 'post'). Strategies treat each key as a separate session,
    so at 9:30 they start fresh (bar count, VWAP) exactly as in the regular-hours backtests."""
    try:
        t = ts.tz_convert("America/New_York") if getattr(ts, "tzinfo", None) else ts
    except Exception:
        t = ts
    hm = t.hour * 60 + t.minute
    day = str(t.date())
    if hm < 9 * 60 + 30:
        return f"{day} pre"
    if hm >= 16 * 60:
        return f"{day} post"
    return day


def load_intraday(symbol: str, period: str = "60d", prepost: bool = False) -> list[tuple]:
    """[(open, high, low, close, volume, day), ...] 5-minute regular-hours bars, ~60 days."""
    import yfinance as yf
    from .universe import quiet
    try:
        with quiet():                                          # no raw library warnings on screen
            df = yf.download(symbol, period=period, interval="5m", progress=False, auto_adjust=False,
                             prepost=prepost)
    except Exception:
        df = None
    if df is None or df.empty:
        _mark_no_data(symbol)
        return []
    cols = {c[0] if isinstance(c, tuple) else c: c for c in df.columns}
    o, h, l, c, v = (df[cols[k]].tolist() for k in ("Open", "High", "Low", "Close", "Volume"))
    days = [session_day(ts) for ts in df.index]
    out = []
    for a, b, x, d, vol, day in zip(o, h, l, c, v, days):
        if not any(map(math.isnan, (a, b, x, d))):
            out.append((a, b, x, d, 0.0 if math.isnan(vol) else float(vol), day))
    return out


def _manage(bars, j, entry, stop, tp, s, eod, day):
    tsb = s.get("time_stop_bars") or 0
    """Manage one long from bar j (the fill bar) on. Returns (result_R_times_R_units, last_bar).
    Conservative: within a bar the stop is checked before any gain; gaps fill at the open."""
    be_r, part_r, frac, trail_r = s["breakeven_at_r"], s["partial_at_r"], s["partial_fraction"], s["trail_r"]
    R = entry - stop
    high, left, result, partial_done, n = entry, 1.0, 0.0, False, len(bars)
    first, j0 = True, j
    while j < n:
        o, h, l, c = bars[j][:4]
        if tsb and j - j0 >= tsb and high < entry + 0.25 * R and not partial_done:
            return result + left * (o - entry) / R, j          # going nowhere: exit at the open
        if eod and day is not None and bars[j][5] != day:          # day ended: sold at last close
            return result + left * (bars[j - 1][3] - entry) / R, j - 1
        if not first and o <= stop:
            return result + left * (o - entry) / R, j
        if l <= stop:
            return result + left * (stop - entry) / R, j
        if not first and h >= tp:
            return result + left * (max(o, tp) - entry) / R, j
        if not first:
            high = max(high, h)
            if high >= entry + be_r * R and stop < entry:
                stop = entry
            if not partial_done and h >= entry + part_r * R:
                result += frac * part_r
                left -= frac
                partial_done = True
                stop = max(stop, entry)
            if partial_done:
                stop = max(stop, high - trail_r * R)
        first = False
        j += 1
    return result + left * (bars[-1][3] - entry) / R, n - 1


def simulate_entries(bars, entries, s: dict, eod: bool = True, placement: dict | None = None):
    """[(signal_bar, result_R)] for strategy entries, one position at a time.
    Without placement: buy at the next open, stop at entry - stop_distance.
    With placement (the default in the trader): a resting limit buy inside the nearest stop
    cluster and a stop beyond the overshoot zone; no fill within the window = no trade."""
    from .placement import PLACEMENT_DEFAULTS, place_long
    out, n, busy_until = [], len(bars), -1
    for i, sd, target_r in sorted(entries):
        if i <= busy_until or i + 1 >= n or sd <= 0:
            continue
        day = bars[i + 1][5] if len(bars[i + 1]) > 5 else None
        if placement is None:
            entry = bars[i + 1][0]
            stop = entry - sd
            j = i + 1
        elif {**PLACEMENT_DEFAULTS, **placement}["mode"] == "reclaim":
            from .placement import find_reclaim, obvious_levels, reclaim_stop
            P_ = {**PLACEMENT_DEFAULTS, **placement}
            window = bars[max(0, i - 400):i + 1]
            pl = place_long(window, placement)
            if not pl:
                continue
            hit = find_reclaim(bars, i + 1, i + 1 + P_["valid_bars"], pl, placement)
            if not hit or hit["bar"] + 1 >= n or (day is not None and bars[hit["bar"]][5] != bars[i][5]):
                continue                                           # no failed stop run: missed, fine
            j = hit["bar"] + 1
            entry = bars[j][0]
            stop = reclaim_stop(hit["sweep_low"], obvious_levels(window, P_["lookback_bars"]),
                                entry, pl["atr"], placement)
            day = bars[j][5] if len(bars[j]) > 5 else None
        else:
            pl = place_long(bars[max(0, i - 400):i + 1], placement)
            if not pl:
                continue
            j, entry = None, None
            for k in range(i + 1, min(n, i + 1 + {**PLACEMENT_DEFAULTS, **placement}["valid_bars"])):
                if day is not None and bars[k][5] != bars[i][5]:
                    break
                if bars[k][2] <= pl["limit"]:
                    j, entry = k, min(bars[k][0], pl["limit"])
                    break
            if j is None:
                continue                                           # never dipped in: missed, fine
            stop = min(pl["stop"], entry - sd * 0.5)
            day = bars[j][5] if len(bars[j]) > 5 else None
        if entry - stop <= 0:
            continue
        target_r = min(target_r, s.get("max_target_r") or target_r)
        r, end = _manage(bars, j, entry, stop, entry + target_r * (entry - stop), s, eod, day)
        out.append((i, r))
        busy_until = end
    return out


def evaluate_strategy(src: str, data: dict, s: dict, cost_r: float | None = None,
                      placement: dict | None = None, after_day: str | None = None) -> dict:
    """Backtest a strategy's entries on intraday data.
    Splits each series in time: train (oldest 60%), valid (next 25%, used to choose), and a locked
    holdout (newest 15%, only ever a final pass/fail check). With after_day, only trades on days
    after it are counted ("forward" results, for champion/challenger testing).
    cost_r charges each trade for spread and slippage (in R); default: measured from live fills."""
    from .learning import measured_cost_r
    from .strategy import run_signals
    cost_r = measured_cost_r() if cost_r is None else cost_r
    sigs = run_signals(src, data)
    parts = {"train": [], "valid": [], "holdout": [], "forward": []}
    for name, bars in data.items():
        c1, c2 = int(len(bars) * 0.60), int(len(bars) * 0.85)
        mode = s.get("placement_mode", "reclaim")
        pl = placement if placement is not None else (None if mode == "market" else {"mode": mode})
        for i, r in simulate_entries(bars, sigs.get(name, []), s, placement=pl):
            if after_day is not None:
                if len(bars[i]) > 5 and bars[i][5] > after_day:
                    parts["forward"].append(r - cost_r)
                continue
            parts["train" if i < c1 else "valid" if i < c2 else "holdout"].append(r - cost_r)
    return {k: metrics(v) for k, v in parts.items()}


def load_intraday_many(symbols: list, period: str = "5d", prepost: bool = True) -> dict:
    """5-minute bars for many symbols in ONE download (used every minute in autopilot)."""
    import yfinance as yf
    from .universe import quiet
    out = {}
    if not symbols:
        return out
    try:
        with quiet():
            df = yf.download(list(symbols), period=period, interval="5m", progress=False,
                             auto_adjust=False, prepost=prepost, group_by="ticker", threads=True)
    except Exception:
        return out
    if df is None or df.empty:
        return out
    for sym in symbols:
        try:
            sub = df[sym] if len(symbols) > 1 else df
            days = [session_day(ts) for ts in sub.index]
            rows = []
            for a, b, x, d, v, day in zip(sub["Open"], sub["High"], sub["Low"], sub["Close"], sub["Volume"], days):
                if not any(map(math.isnan, (a, b, x, d))):
                    rows.append((a, b, x, d, 0.0 if math.isnan(v) else float(v), day))
            if rows:
                out[sym] = rows
        except Exception:
            continue
    return out


def load_bars(symbol: str) -> list[tuple]:
    """[(open, high, low, close), ...] hourly bars, about 2 years. Empty list if unavailable."""
    import yfinance as yf
    from .universe import quiet
    try:
        with quiet():
            df = yf.download(symbol, period="730d", interval="60m", progress=False, auto_adjust=False)
    except Exception:
        return []
    if df is None or df.empty:
        return []
    cols = {c[0] if isinstance(c, tuple) else c: c for c in df.columns}
    o, h, l, c = (df[cols[k]].tolist() for k in ("Open", "High", "Low", "Close"))
    return [(a, b, x, d) for a, b, x, d in zip(o, h, l, c) if not any(map(math.isnan, (a, b, x, d)))]


# ---------------- simulation ----------------
_prep_cache: dict = {}


def _prepare(bars, fast, slow, atr_n, stop_atr):
    """Entry signals and risk per bar, computed once per price series (they don't depend on settings)."""
    key = (id(bars), len(bars), fast, slow, atr_n, stop_atr)
    if key in _prep_cache:
        return _prep_cache[key]
    n = len(bars)
    closes = [b[3] for b in bars]
    pre = [0.0]
    for c in closes:
        pre.append(pre[-1] + c)
    tr = [0.0] + [max(bars[k][1] - bars[k][2], abs(bars[k][1] - bars[k - 1][3]), abs(bars[k][2] - bars[k - 1][3]))
                  for k in range(1, n)]
    tpre = [0.0]
    for x in tr:
        tpre.append(tpre[-1] + x)
    sig, risk = [False] * n, [0.0] * n
    for i in range(slow + 1, n - 1):
        f = (pre[i + 1] - pre[i + 1 - fast]) / fast
        sl = (pre[i + 1] - pre[i + 1 - slow]) / slow
        o, h, l, c = bars[i]
        if c > sl and f > sl and l <= f < c:                      # pullback bounce in an uptrend
            sig[i] = True
            risk[i] = stop_atr * (tpre[i + 1] - tpre[i + 1 - atr_n]) / atr_n
    if len(_prep_cache) > 64:
        _prep_cache.clear()
    _prep_cache[key] = (sig, risk)
    return sig, risk


def simulate(bars: list[tuple], s: dict, fast=35, slow=140, atr_n=14, stop_atr=2.0, target_r=3.0) -> list[float]:
    """Trade results in R, applying the management settings bar by bar.
    Conservative fills: within a bar the stop is checked before any gain; gaps fill at the open."""
    sig, risk = _prepare(bars, fast, slow, atr_n, stop_atr)
    be_r, part_r, frac, trail_r = s["breakeven_at_r"], s["partial_at_r"], s["partial_fraction"], s["trail_r"]
    out, i, n = [], slow + 1, len(bars)
    while i < n - 1:
        if not sig[i] or risk[i] <= 0:
            i += 1
            continue
        entry, R = bars[i + 1][0], risk[i]
        stop, tp, high = entry - R, entry + target_r * R, entry
        left, result, partial_done = 1.0, 0.0, False
        be_px, part_px = entry + be_r * R, entry + part_r * R
        j = i + 1
        while j < n:
            o, h, l, c = bars[j]
            if o <= stop:                                              # gap through the stop
                result += left * (o - entry) / R
                break
            if l <= stop:
                result += left * (stop - entry) / R
                break
            if h >= tp:
                result += left * (max(o, tp) - entry) / R
                break
            if h > high:
                high = h
            if high >= be_px and stop < entry:
                stop = entry
            if not partial_done and h >= part_px:
                result += frac * part_r
                left -= frac
                partial_done = True
                if stop < entry:
                    stop = entry
            if partial_done and high - trail_r * R > stop:
                stop = high - trail_r * R
            j += 1
        else:
            result += left * (bars[-1][3] - entry) / R                 # still open at the end
        out.append(result)
        i = j + 1
    return out


def metrics(rs: list[float]) -> dict:
    if not rs:
        return {"trades": 0, "expectancy_r": 0.0, "win_rate": 0.0, "not_losing": 0.0,
                "profit_factor": 0.0, "max_dd_r": 0.0, "total_r": 0.0}
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    gains, losses = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    return {"trades": len(rs), "expectancy_r": round(sum(rs) / len(rs), 3),
            "win_rate": round(sum(r > 0.01 for r in rs) / len(rs), 3),
            "not_losing": round(sum(r > -0.01 for r in rs) / len(rs), 3),
            "profit_factor": round(gains / losses, 2) if losses else 99.0,
            "max_dd_r": round(dd, 2), "total_r": round(sum(rs), 2)}


def _score(m):
    return m["expectancy_r"] - 0.01 * m["max_dd_r"] if m["trades"] >= MIN_TRADES else -99


def _run(data: dict, s: dict, part: str) -> dict:
    rs = []
    for bars in data.values():
        cut = int(len(bars) * 0.7)
        rs += simulate(bars[:cut] if part == "train" else bars[cut - 141:] if part == "valid" else bars, s)
    return metrics(rs)


# ---------------- tuning ----------------
def current_settings(M: dict) -> dict:
    return {k: M[k] for k in TUNABLE}


def tune(M: dict, symbols: list[str], loader=load_bars) -> dict:
    """Search the allowed settings on older data, confirm on newer data, adopt only if better."""
    data = {s: b for s in dict.fromkeys(symbols + basket()) if len(b := loader(s)) > 300}
    if not data:
        log("tune_skipped", reason="no price history available")
        return {"adopted": False, "reason": "no data"}
    base = current_settings(M)
    best, best_train = base, _score(_run(data, base, "train"))
    for combo in itertools.product(*TUNABLE.values()):
        s = dict(zip(TUNABLE, combo))
        sc = _score(_run(data, s, "train"))
        if sc > best_train + 1e-9:
            best, best_train = s, sc
    v_base, v_best = _run(data, base, "valid"), _run(data, best, "valid")
    adopt = (best != base and v_best["trades"] >= MIN_TRADES
             and v_best["expectancy_r"] > v_base["expectancy_r"] + 0.02 and v_best["expectancy_r"] > 0
             and v_best["max_dd_r"] <= v_base["max_dd_r"] * 1.25 + 1)
    prev = read_json(TUNED_FILE) or {}
    result = {"date": now().isoformat(timespec="minutes"), "symbols": sorted(data),
              "placement": prev.get("placement"), "placement_mode": prev.get("placement_mode"),
              "current": base, "candidate": best, "valid_current": v_base, "valid_candidate": v_best,
              "adopted": adopt, "settings": best if adopt else (read_json(TUNED_FILE) or {}).get("settings")}
    write_json(TUNED_FILE, result)
    log("tune", adopted=adopt, valid_expectancy_now=v_base["expectancy_r"],
        valid_expectancy_candidate=v_best["expectancy_r"], candidate=best)
    return result


PLACEMENT_MODES = ["reclaim", "limit", "market"]


def tune_placement(M: dict, symbols: list, loader=None) -> dict:
    """Compare entry placement methods on real 5-minute bars; switch only on clear evidence."""
    from .strategy import active_source
    loader = loader or load_intraday
    data = {s: b for s in dict.fromkeys(list(symbols) + basket()) if len(b := loader(s)) > 500}
    if not data:
        return {"placement_adopted": False, "reason": "no intraday data"}
    src, cur_mode = active_source(), M.get("placement_mode", "reclaim")
    res = {m: evaluate_strategy(src, data, {**M, "placement_mode": m}) for m in PLACEMENT_MODES}
    best = max(PLACEMENT_MODES, key=lambda m: (_score(res[m]["train"]), m == cur_mode))
    v_cur, v_best = res[cur_mode]["valid"], res[best]["valid"]
    adopt = (best != cur_mode and v_best["trades"] >= 20 and v_best["expectancy_r"] > v_cur["expectancy_r"] + 0.03
             and v_best["max_dd_r"] <= v_cur["max_dd_r"] * 1.1 + 1)
    d = read_json(TUNED_FILE) or {}
    d["placement"] = {"date": now().isoformat(timespec="minutes"), "current": cur_mode, "best_on_older": best,
                      "valid": {m: res[m]["valid"] for m in PLACEMENT_MODES}, "adopted": adopt}
    if adopt:
        d["placement_mode"] = best
    write_json(TUNED_FILE, d)
    log("tune_placement", current=cur_mode, best=best, adopted=adopt,
        valid={m: res[m]["valid"]["expectancy_r"] for m in PLACEMENT_MODES})
    return d["placement"]


def apply_tuned(M: dict) -> dict:
    """Management settings with adopted tuning merged in (only allowed values, nothing else)."""
    d = read_json(TUNED_FILE) or {}
    t = d.get("settings") or {}
    for k, v in t.items():
        if k in TUNABLE and v in TUNABLE[k]:
            M[k] = v
    if d.get("placement_mode") in PLACEMENT_MODES:
        M["placement_mode"] = d["placement_mode"]
    return M


def tune_due(days: int = 7) -> bool:
    import datetime as dt
    d = (read_json(TUNED_FILE) or {}).get("date")
    if not d:
        return True
    try:
        t = dt.datetime.fromisoformat(d)
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return now() - t > dt.timedelta(days=days)
    except (ValueError, TypeError):
        return True
