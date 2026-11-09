"""Dynamic stock universe: rebuilt from the live market, no hand-made list.

Stage 1  discover   Yahoo's live screens (most active, gainers, losers, small-cap movers, growth),
                    up to 250 symbols each. Only stocks trading now appear there, so renamed or
                    delisted tickers never enter.
Stage 2  filter     one batch download of daily bars: affordable (one share within the max order),
                    price >= $2, >= $20M traded per day, daily range 1.5%-8% (moves enough for
                    intraday setups, not wildly). Kept: the 15 most liquid (liquidity leaders,
                    e.g. NVDA, AAPL) plus the top movers by liquidity x movement, up to 55.
Stage 3  (scanner)  5-minute backtest of the live strategy on those 40, then live Robinhood checks.
If the screens are unavailable, the last universe built is used (cached), never a fixed list.
"""
from __future__ import annotations

import contextlib
import io
import logging
import math

from .common import DATA, log, now, read_json, write_json

UNIVERSE_FILE = DATA.parent / "universe.json"
BROKER = None          # set when connected to Robinhood: then your Robinhood lists are the universe
OVERNIGHT_INELIGIBLE: list = []   # in the universe, but skipped during the overnight session
LIST_SYMBOLS: list = []           # what your Robinhood lists contained at the last build
SCREENS = ["most_actives", "day_gainers", "day_losers", "small_cap_gainers",
           "aggressive_small_caps", "growth_technology_stocks", "undervalued_growth_stocks"]
FILTER = {"min_price": 2.0, "min_dollar_volume": 20_000_000, "min_range_pct": 0.015,
          "max_range_pct": 0.08, "keep": 40, "leaders": 15}


@contextlib.contextmanager
def quiet():
    """Silence Yahoo's library output (it prints raw warnings like 'possibly delisted')."""
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield


def discover(screens=SCREENS, fetch=None) -> list[str]:
    """Symbols from Yahoo's live market screens (US stocks and ETFs only)."""
    out = []
    for name in screens:
        try:
            quotes = (fetch or _fetch_screen)(name)
        except Exception as e:
            log("universe_screen_error", screen=name, error=repr(e)[:120])
            continue
        for q in quotes or []:
            sym = str(q.get("symbol") or "")
            if (sym and sym.isascii() and "." not in sym and "^" not in sym and "=" not in sym
                    and q.get("quoteType", "EQUITY") in ("EQUITY", "ETF")
                    and str(q.get("market", "us_market")).startswith("us")):
                out.append(sym.upper())
    return list(dict.fromkeys(out))


def _fetch_screen(name: str) -> list[dict]:
    import yfinance as yf
    with quiet():
        if hasattr(yf, "screen"):                                   # newer yfinance
            r = yf.screen(name, count=250)
        else:                                                       # older yfinance
            s = yf.Screener()
            s.set_predefined_body(name)
            r = s.response
    return (r or {}).get("quotes", [])


def _daily(symbols: list[str]) -> dict:
    """{symbol: [(open, high, low, close, volume), ...]} ~1 month of daily bars, one batch call."""
    import yfinance as yf
    out = {}
    for k in range(0, len(symbols), 200):
        chunk = symbols[k:k + 200]
        try:
            with quiet():
                df = yf.download(chunk, period="1mo", interval="1d", group_by="ticker", progress=False,
                                 auto_adjust=False, threads=True)
        except Exception:
            continue                                   # Yahoo unavailable: treated as "no daily data"
        if df is None or df.empty:
            continue
        for sym in chunk:
            try:
                sub = df[sym] if len(chunk) > 1 else df
                rows = [(o, h, l, c, v) for o, h, l, c, v in zip(sub["Open"], sub["High"], sub["Low"],
                                                                 sub["Close"], sub["Volume"])
                        if not any(map(math.isnan, (o, h, l, c, v)))]
                if rows:
                    out[sym] = rows
            except Exception:
                continue
    return out


def filter_rank(daily: dict, max_order_usd: float, f=FILTER) -> list[dict]:
    rows = []
    for sym, bars in daily.items():
        if len(bars) < 10:
            continue
        px = bars[-1][3]
        dv = sum(b[3] * b[4] for b in bars[-20:]) / len(bars[-20:])
        rng = sum((b[1] - b[2]) / b[3] for b in bars[-20:] if b[3]) / len(bars[-20:])
        if (px < f["min_price"] or px * 1.002 > max_order_usd or dv < f["min_dollar_volume"]
                or not f["min_range_pct"] <= rng <= f["max_range_pct"]):
            continue
        rows.append({"symbol": sym, "price": round(px, 2), "dollar_volume": round(dv),
                     "range_pct": round(rng, 4), "score": math.log10(dv) * rng})
    # Liquidity leaders (tightest spreads, cleanest fills) are always included, plus the top movers.
    leaders = sorted(rows, key=lambda r: r["dollar_volume"], reverse=True)[:f.get("leaders", 15)]
    movers = sorted(rows, key=lambda r: r["score"], reverse=True)
    out, seen = [], set()
    for r in leaders + movers:
        if r["symbol"] not in seen:
            out.append(r)
            seen.add(r["symbol"])
        if len(out) >= f["keep"] + f.get("leaders", 15):
            break
    return out


def from_robinhood(cfg: dict, broker) -> tuple[list[str], str]:
    """Your Robinhood lists as the universe; in 24/5 mode only stocks Robinhood marks as eligible
    for the overnight session. Returns (symbols, description)."""
    names = (cfg.get("management") or {}).get("robinhood_lists") or None
    lists = broker.watchlist_symbols(names)
    syms = list(dict.fromkeys(s_ for v in lists.values() for s_ in v))
    global LIST_SYMBOLS
    LIST_SYMBOLS = sorted(syms)
    desc = ", ".join(f"{k} ({len(v)})" for k, v in lists.items()) or "none found"
    if not syms:
        return [], f"Robinhood lists: {desc}"
    trad = broker.tradability(syms)
    syms = [s_ for s_ in syms if trad.get(s_, {}).get("tradable") is not False]
    global OVERNIGHT_INELIGIBLE
    OVERNIGHT_INELIGIBLE = sorted(s_ for s_ in syms if trad.get(s_, {}).get("overnight") is False)
    if "overnight" in (cfg.get("sessions") or []):
        if any(trad.get(s_, {}).get("overnight") is not None for s_ in syms):
            desc += (f"; {len(OVERNIGHT_INELIGIBLE)} not eligible overnight (traded 7 am-8 pm only)")
        else:
            desc += "; 24-hour eligibility not reported by Robinhood"
    log("universe_source", source="Robinhood lists", lists=desc, symbols=len(syms))
    return syms, f"Robinhood lists: {desc}"


def build(cfg: dict, fetch=None, daily_loader=None, broker=None) -> list[str]:
    """Today's universe. From your Robinhood lists when connected (and they contain stocks),
    otherwise from Yahoo's live screens. Cached; falls back to the last good one."""
    cached = read_json(UNIVERSE_FILE) or {}
    broker = broker or BROKER
    try:
        source = "Yahoo market screens"
        found = []
        if broker is not None and hasattr(broker, "watchlist_symbols"):
            try:
                found, source = from_robinhood(cfg, broker)
            except Exception as e:
                log("universe_source", source="Robinhood lists unavailable", error=str(e)[:120])
                found = []
        user_list = bool(found)
        if not found:
            found = discover(fetch=fetch)
        if not found:
            raise RuntimeError("no symbols from the market screens")
        daily = (daily_loader or _daily)(found)
        f = dict(FILTER)
        if user_list:                     # your list: same generic filters, no top-N cut, no leader bias
            f.update(keep=len(found), leaders=0)
        ranked = filter_rank(daily, cfg["limits"]["max_order_usd"], f) if daily else []
        if not ranked and user_list:
            ranked = [{"symbol": s_, "why": "no daily data; checked live later"} for s_ in found]
        if not ranked:
            raise RuntimeError("no symbol passed the liquidity/price/movement filter")
        syms = [r["symbol"] for r in ranked]
        write_json(UNIVERSE_FILE, {"built": now().isoformat(timespec="minutes"), "built_day": _et_day(),
                                   "source": source, "discovered": len(found), "symbols": syms, "details": ranked,
                                   "overnight_ineligible": OVERNIGHT_INELIGIBLE if user_list else [],
                                   "list_symbols": LIST_SYMBOLS if user_list else []})
        log("universe", source=source, discovered=len(found), passed_filter=len(syms), top=", ".join(syms[:8]))
        return syms
    except Exception as e:
        syms = cached.get("symbols", [])
        log("universe_fallback", error=str(e)[:120], using=f"last universe ({cached.get('built', 'none')})")
        return syms


def _et_day() -> str:
    """Trading date in New York (the universe is per trading day, not per UTC day)."""
    from zoneinfo import ZoneInfo
    import datetime as _dt
    return _dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def today_universe(cfg: dict, **kw) -> list[str]:
    """Build once per New York trading day (or reuse today's)."""
    d = read_json(UNIVERSE_FILE) or {}
    want_rh = (kw.get("broker") or BROKER) is not None
    same_source = not want_rh or str(d.get("source", "")).startswith("Robinhood lists")
    if d.get("symbols") and d.get("built_day") == _et_day() and same_source:
        return d["symbols"]
    return build(cfg, **kw)                 # new day, or now connected to Robinhood: rebuild from your lists


def cached() -> list[str]:
    return (read_json(UNIVERSE_FILE) or {}).get("symbols", [])


def overnight_ineligible() -> set:
    return set((read_json(UNIVERSE_FILE) or {}).get("overnight_ineligible", []))


def refresh(cfg: dict, broker, **kw) -> tuple[bool, str]:
    """Re-read your Robinhood lists; rebuild the universe if they changed (or it's a new day).
    Returns (rebuilt, description)."""
    d = read_json(UNIVERSE_FILE) or {}
    names = (cfg.get("management") or {}).get("robinhood_lists") or None
    try:
        now_syms = sorted(dict.fromkeys(s_ for v in broker.watchlist_symbols(names).values() for s_ in v))
    except Exception as e:
        return False, f"lists unavailable ({str(e)[:80]})"
    old = d.get("list_symbols") or []
    if now_syms == old and d.get("built_day") == _et_day():
        return False, "lists unchanged"
    added, removed = sorted(set(now_syms) - set(old)), sorted(set(old) - set(now_syms))
    syms = build(cfg, broker=broker, **kw)
    desc = (f"added {', '.join(added) or '-'}; removed {', '.join(removed) or '-'}; universe now {len(syms)}"
            if old else f"new day: universe {len(syms)}")
    log("universe_refresh", change=desc)
    return True, desc
