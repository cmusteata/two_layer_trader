"""Activity controller: enough trades to learn from, without giving up the stop rule.

Level 0  strict   entry only after a failed stop run within 30 min; no longs on a red market   5 stocks
Level 1  normal   failed stop run within 60 min; red market = half risk  12 stocks  (start)
Level 2  active   enter on the signal at once; stop still placed beyond  15 stocks
                  the obvious levels (never just under one)

After a regular session with no buys -> one level up. When recent trades lose money -> one level
down. Risk per trade and all account limits are the same at every level.
"""
from __future__ import annotations

import json

from .common import DATA, JOURNAL, log, read_json, write_json

ACTIVITY_FILE = DATA / "activity.json"
LEVELS = {
    0: {"name": "strict", "mode": "reclaim", "placement": {"valid_bars": 6, "sweep_min_atr": 0.05}, "max_symbols": 5},
    1: {"name": "normal", "mode": "reclaim", "placement": {"valid_bars": 12, "sweep_min_atr": 0.0}, "max_symbols": 12},
    2: {"name": "active", "mode": "market_safe", "placement": {}, "max_symbols": 15},
}
START_LEVEL = 1


def level() -> int:
    return int((read_json(ACTIVITY_FILE) or {}).get("level", START_LEVEL))


def settings() -> dict:
    return LEVELS[level()]


def _buys_on(day: str) -> int:
    if not JOURNAL.exists():
        return 0
    n = 0
    for line in JOURNAL.read_text(errors="replace").splitlines():
        if '"ORDER sent"' in line and '"buy"' in line:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("ts", "").startswith(day) or day in r.get("ts", ""):
                n += 1
    return n


def evaluate(day: str, losing: bool) -> int:
    """Once per trading day, after the regular session. Returns the new level."""
    d = read_json(ACTIVITY_FILE) or {"level": START_LEVEL}
    if d.get("evaluated") == day:
        return d["level"]
    lv, why = d.get("level", START_LEVEL), "no change"
    if losing:                                          # never more active while losing
        if lv > 0:
            lv, why = lv - 1, "recent trades losing money: more selective"
        else:
            why = "recent trades losing money: staying strict"
    elif _buys_on(day) == 0 and lv < max(LEVELS):
        lv, why = lv + 1, "no trades in the session: more active"
    write_json(ACTIVITY_FILE, {"level": lv, "evaluated": day})
    log("activity_level", level=lv, name=LEVELS[lv]["name"], why=why,
        entries=LEVELS[lv]["mode"], stocks=LEVELS[lv]["max_symbols"])
    return lv
