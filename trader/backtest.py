"""5-minute bars from Yahoo for learnmode.py: the source when Robinhood has none."""
from __future__ import annotations

import math

from .common import DATA, log, now, read_json, write_json

NO_DATA_FILE = DATA.parent / "no_data_symbols.json"


def _mark_no_data(symbol: str) -> None:
    d = read_json(NO_DATA_FILE) or {}
    if symbol not in d:
        log("symbol_no_data", ticker=symbol, effect="no bars from Yahoo (renamed or delisted?)")
    d[symbol] = now().isoformat(timespec="minutes")
    write_json(NO_DATA_FILE, d)


def session_day(ts) -> str:
    """Day key for a bar: the date for regular hours (9:30-16:00 ET); premarket and after-hours bars
    get their own keys ('2026-11-05 pre' / 'post'), so each is a separate session."""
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


def load_intraday_many(symbols: list, period: str = "5d", prepost: bool = True) -> dict:
    """5-minute bars for many symbols in ONE download."""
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
