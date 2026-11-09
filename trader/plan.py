"""The plan: Claude proposes it, this file checks it, the executor follows it."""
from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass

from .common import PLAN_FILE, log, now, read_json, round_px, write_json


@dataclass
class StockPlan:
    ticker: str
    stance: str                  # buy | hold | exit
    entry_below: float | None    # buy when price <= this
    target_usd: float            # desired position size
    stop_loss: float | None      # sell all when price <= this
    take_profit: float | None    # sell all when price >= this
    reason: str = ""
    event_risk: bool = False     # earnings or major news within ~1 trading day: no new buys


def _pos(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def stop_band(daily_range_pct: float | None, limits: dict) -> tuple[float, float]:
    """Allowed stop distance for one stock: about 0.3x to 2x its typical daily range, kept inside
    0.5%-25%. Without volatility data: the config band (default 2%-15%)."""
    lo, hi = limits["stop_distance_pct"]
    if not daily_range_pct or daily_range_pct <= 0:
        return lo, hi
    return max(0.005, 0.3 * daily_range_pct), min(0.25, max(2.0 * daily_range_pct, 0.01))


def check(raw: dict, prices: dict, limits: dict, tickers: list, min_rr: float = 1.5,
          ranges: dict | None = None) -> dict[str, StockPlan]:
    """Never trust the model's numbers: clamp or drop anything outside the limits.
    ranges: {ticker: typical daily range} -> per-stock stop band."""
    out = {}
    for item in raw.get("stocks", raw.get("tickers", [])):
        t = str(item.get("ticker", "")).upper()
        px = prices.get(t)
        if t not in tickers or not px:
            continue
        lo, hi = stop_band((ranges or {}).get(t), limits)
        stance = item.get("stance") if item.get("stance") in ("buy", "hold", "exit") else "hold"
        entry, stop, tp = _pos(item.get("entry_below")), _pos(item.get("stop_loss")), _pos(item.get("take_profit"))
        target = min(_pos(item.get("target_usd", item.get("target_position_usd"))) or 0, limits["max_position_usd"])
        fixes = []
        if entry and entry > px * 1.005:
            entry = round_px(px * 1.005)
            fixes.append("entry was above market")
        if stop:
            dist = (px - stop) / px
            if dist < lo - 1e-3:                       # too close (or above price): nearest allowed
                stop = round_px(px * (1 - lo))
                fixes.append(f"stop too close, moved to {lo:.0%} below")
            elif dist > hi + 1e-3:                     # too far: nearest allowed
                stop = round_px(px * (1 - hi))
                fixes.append(f"stop too far, moved to {hi:.0%} below")
        if stance == "buy" and entry and stop and stop > entry * (1 - lo) + 1e-9:
            stop = round_px(entry * (1 - lo))          # stop must sit below the entry, not just the price
            fixes.append(f"stop must be at least {lo:.0%} below the entry, moved to {stop}")
        if tp and tp <= px:
            tp = None
            fixes.append("take-profit was below market")
        if stance == "buy" and entry and stop and tp and entry > stop:
            rr = (tp - entry) / (entry - stop)
            if rr < min_rr - 1e-9:
                stance = "hold"
                fixes.append(f"reward/risk {rr:.2f} below {min_rr} -> hold")
        if stance == "buy" and not (entry and stop and target > 0):
            stance = "hold"
            fixes.append("buy without entry/stop/size -> hold")
        event = bool(item.get("event_risk"))
        if event and stance == "buy":
            stance = "hold"
            fixes.append("earnings/major event close -> hold")
        if fixes:
            log("plan_fixed", ticker=t, fixes="; ".join(fixes))
        out[t] = StockPlan(t, stance, entry, target, stop, tp, str(item.get("reason", item.get("rationale", "")))[:1200],
                           event)
    return out


def save(plans: dict[str, StockPlan], source: str) -> None:
    """Update the given symbols; plans for other symbols are kept."""
    d = read_json(PLAN_FILE) or {}
    stocks = d.get("stocks", {}) if "created_at" not in d else {}     # ignore old single-plan format
    for t, p in plans.items():
        stocks[t] = {**asdict(p), "created_at": now().isoformat(), "source": source}
    write_json(PLAN_FILE, {"stocks": stocks})


def load(tickers: list | None = None) -> tuple[dict[str, StockPlan], dict[str, float]]:
    """Returns (plans, age_in_minutes) for each symbol that has a plan."""
    d = read_json(PLAN_FILE) or {}
    if "created_at" in d:                                             # old format: start fresh
        return {}, {}
    plans, ages = {}, {}
    for t, p in d.get("stocks", {}).items():
        if tickers and t not in tickers:
            continue
        created = dt.datetime.fromisoformat(p.pop("created_at"))
        p.pop("source", None)
        plans[t] = StockPlan(**p)
        ages[t] = (now() - created).total_seconds() / 60
    return plans, ages
