"""Daily stock selection for auto mode (from the dynamic universe in universe.py).

Before the open, rank a watchlist of liquid stocks and make the best one the active stock (only
when no position is open). Ranking: how the live strategy has actually performed on each stock
over ~60 days of 5-minute bars (newest part weighted, after measured costs), and whether it's
tradable with the current account (enough liquidity, one share affordable within the limits).
"""
from __future__ import annotations

from . import backtest
from .common import SYMBOL_FILE, log, read_json, write_json

def rank(cfg: dict, loader=None, watchlist=None, extra=()) -> list[dict]:
    from .strategy import active_source
    loader = loader or backtest.load_intraday
    M, L = cfg["management"], cfg["limits"]
    src = active_source()
    rows = []
    from .backtest import skipped_symbols
    from .universe import today_universe
    skip = skipped_symbols()
    pool = [s_ for s_ in dict.fromkeys(list(watchlist or cfg.get("watchlist") or today_universe(cfg)) + list(extra))
            if s_ not in skip]
    if loader is None:                                       # one batch download for the whole pool
        batch = backtest.load_intraday_many(pool, period="60d", prepost=False)
        loader = lambda s_: batch.get(s_, [])
    for sym in pool:
        bars = loader(sym)
        if len(bars) < 500:
            continue
        px = bars[-1][3]
        last_day = bars[-1][5]
        day_bars = [b for b in bars if b[5] == last_day] or bars[-78:]
        dollar_vol = sum(b[3] * b[4] for b in day_bars)
        if px * 1.002 > L["max_order_usd"]:
            rows.append({"symbol": sym, "price": round(px, 2), "score": -99, "why": "one share above max order"})
            continue
        if dollar_vol < 20_000_000:
            rows.append({"symbol": sym, "price": round(px, 2), "score": -99, "why": "not liquid enough"})
            continue
        res = backtest.evaluate_strategy(src, {sym: bars}, M)
        v, t = res["valid"], res["train"]
        n = v["trades"] + t["trades"]
        if n < 8:
            rows.append({"symbol": sym, "price": round(px, 2), "score": -50, "why": f"only {n} setups in 60 days"})
            continue
        # weight the newer period more; small samples count less
        exp = 0.6 * v["expectancy_r"] + 0.4 * t["expectancy_r"]
        # trades are how the system learns: frequent setups get a small bonus
        score = exp * min(1.0, n / 30) - 0.01 * v["max_dd_r"] + 0.002 * min(n, 60)
        rows.append({"symbol": sym, "price": round(px, 2), "score": round(score, 4), "trades": n,
                     "expectancy_r": round(exp, 3), "why": "ok"})
    return sorted(rows, key=lambda r: r["score"], reverse=True)


_RANK_CACHE: dict = {}


def candidates(cfg: dict, loader=None, extra=()) -> list[str]:
    from .backtest import skipped_symbols
    skip = skipped_symbols()
    """Every stock worth trying, best first: ranked by the strategy's record on today's dynamic
    universe, then the rest of the universe, then the stocks already being traded."""
    order = []
    try:
        from .universe import _et_day
        key = (_et_day(), tuple(extra))
        if loader is None and key in _RANK_CACHE:
            rows = _RANK_CACHE[key]                          # ranking reused within the day
        else:
            rows = rank(cfg, loader, extra=extra)
            if loader is None:
                _RANK_CACHE[key] = rows
        order += [r["symbol"] for r in rows if r["why"] == "ok" and r["score"] > 0]
        order += [r["symbol"] for r in rows if r["why"] == "ok" and r["score"] <= 0]
    except Exception as e:
        log("scan_error", error=repr(e)[:160])
    from .universe import cached
    for s_ in cached() + list(extra):
        if s_ and s_ not in order:
            order.append(s_)
    return [s_ for s_ in order if s_ not in skip]


def save_symbols(symbols: list) -> None:
    write_json(SYMBOL_FILE, {"symbol": symbols[0], "symbols": symbols})


def active_symbols() -> list:
    d = read_json(SYMBOL_FILE) or {}
    return d.get("symbols") or ([d["symbol"]] if d.get("symbol") else [])


def pick(cfg: dict, holding: bool, loader=None, watchlist=None) -> dict:
    """Make the best-ranked stock active (never while a position is open)."""
    cur = (read_json(SYMBOL_FILE) or {}).get("symbol")
    if holding:
        return {"changed": False, "symbol": cur, "why": "position open; keep current stock"}
    rows = rank(cfg, loader, watchlist, extra=[cur] if cur else [])
    best = next((r for r in rows if r["score"] > 0), None)
    if not best:
        log("scan", result="no stock with a positive record; keeping current", current=cur)
        return {"changed": False, "symbol": cur, "why": "no positive candidate", "ranking": rows[:5]}
    cur_row = next((r for r in rows if r["symbol"] == cur), None)
    if cur_row and cur_row["score"] >= best["score"] - 0.02:
        return {"changed": False, "symbol": cur, "why": "current stock is (nearly) the best", "ranking": rows[:5]}
    write_json(SYMBOL_FILE, {"symbol": best["symbol"]})
    log("scan", switched_to=best["symbol"], from_=cur, expectancy_r=best["expectancy_r"], trades=best["trades"])
    return {"changed": True, "symbol": best["symbol"], "why": "best record", "ranking": rows[:5]}
