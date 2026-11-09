"""Where to put the buy and the stop, based on where other traders' stops are.

Most traders put stops just below obvious levels: recent swing lows, the day's low, the prior
day's low, and round numbers. Price often dips through those levels, triggers the stops, and
reverses. So, for a long trade:
- the buy is a resting limit INSIDE that stop cluster (a bit below the obvious level), and
- the stop goes well BELOW the zone an overshoot usually reaches, never on a round number and
  never just under another obvious level.
If the price never dips into the zone, there is no trade: a missed trade is accepted.

bars: (open, high, low, close, volume, day) 5-minute bars, oldest first.
"""
from __future__ import annotations

PLACEMENT_DEFAULTS = {
    "lookback_bars": 36,        # look for swing lows in the last 3 hours (plus today/prior-day lows)
    "max_zone_atr": 3.0,        # only use levels within 3 average ranges below the price
    "entry_into_zone_atr": 0.25,  # buy 0.25 range below the level, where stops get triggered
    "stop_beyond_atr": 1.0,     # stop 1 range below the buy: past where overshoots usually reach
    "clear_level_atr": 0.25,    # keep the stop at least this far below any other obvious level
    "valid_bars": 6,            # the setup waits 30 minutes, then is cancelled (missed)
    "mode": "reclaim",          # reclaim: buy only after a dip below the level closes back above it
                                # (the stop run happened and failed); limit: resting buy in the zone
    "sweep_min_atr": 0.05,      # reclaim: the dip must go at least this far below the level
}


def atr(bars, n=14):
    if len(bars) < 2:
        return 0.0
    trs = []
    for k in range(max(1, len(bars) - n), len(bars)):
        h, l, pc = bars[k][1], bars[k][2], bars[k - 1][3]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs) if trs else 0.0


def round_step(px: float) -> float:
    return 1.0 if px >= 20 else 0.5 if px >= 5 else 0.1 if px >= 1 else 0.05


def obvious_levels(bars, lookback: int) -> list[float]:
    """Prices where stops tend to cluster just below: swing lows, today's low, prior day's low,
    and round numbers."""
    if not bars:
        return []
    lv = set()
    recent = bars[-lookback:]
    for k in range(2, len(recent) - 2):            # swing low: lower than 2 bars on each side
        l = recent[k][2]
        if l < min(recent[k - 1][2], recent[k - 2][2], recent[k + 1][2], recent[k + 2][2]):
            lv.add(l)
    day = bars[-1][5] if len(bars[-1]) > 5 else None
    if day is not None:
        today = [b for b in bars if b[5] == day]
        lv.add(min(b[2] for b in today))
        before = [b for b in bars if b[5] != day]
        if before:
            pd = before[-1][5]
            lv.add(min(b[2] for b in before if b[5] == pd))
    px = bars[-1][3]
    step = round_step(px)
    r = (px // step) * step
    for k in range(0, 4):
        lv.add(round(r - k * step, 6))
    return sorted(lv)


def place_long(bars, p: dict | None = None) -> dict | None:
    """{'limit', 'stop', 'level', 'atr'} for a resting buy below the nearest obvious level, or None
    if there's no usable level (then: no trade)."""
    p = {**PLACEMENT_DEFAULTS, **(p or {})}
    if len(bars) < 20:
        return None
    px, a = bars[-1][3], atr(bars)
    if a <= 0:
        return None
    levels = obvious_levels(bars, p["lookback_bars"])
    below = [x for x in levels if px - p["max_zone_atr"] * a <= x < px]
    if not below:
        return None
    level = max(below)                               # the nearest obvious support below the price
    limit = level - p["entry_into_zone_atr"] * a
    stop = limit - p["stop_beyond_atr"] * a
    # keep the stop clear of other obvious levels and round numbers (where the next sweep goes)
    step = round_step(px)
    for _ in range(6):
        hazards = [x for x in levels if stop <= x < stop + p["clear_level_atr"] * a]
        rn = (stop // step) * step + step            # nearest round number above the stop
        if rn - stop < p["clear_level_atr"] * a:
            hazards.append(rn)
        if not hazards:
            break
        stop = min(hazards) - p["clear_level_atr"] * a
    if stop <= 0 or limit <= stop:
        return None
    return {"limit": limit, "stop": stop, "level": level, "atr": a}


def find_reclaim(bars, start: int, end: int, plc: dict, p: dict | None = None) -> dict | None:
    """Within bars[start:end], a stop run below plc['level'] that closed back above it.
    Returns {'bar', 'sweep_low'} for the reclaim bar, or None. Uses only bars up to that bar."""
    p = {**PLACEMENT_DEFAULTS, **(p or {})}
    level, a = plc["level"], plc["atr"]
    low = None
    for k in range(start, min(end, len(bars))):
        b = bars[k]
        if low is None:
            if b[2] <= level - p["sweep_min_atr"] * a:
                low = b[2]
                if b[3] > level:                       # swept and reclaimed in the same bar
                    return {"bar": k, "sweep_low": low}
            continue
        low = min(low, b[2])
        if low < level - p["max_zone_atr"] * a:        # broke down for real: no trade
            return None
        if b[3] > level:
            return {"bar": k, "sweep_low": low}
    return None


def reclaim_stop(sweep_low: float, levels: list, px: float, a: float, p: dict | None = None) -> float:
    """Stop below the actual sweep low plus a buffer, clear of other levels and round numbers."""
    p = {**PLACEMENT_DEFAULTS, **(p or {})}
    stop = sweep_low - p["stop_beyond_atr"] * a
    step = round_step(px)
    for _ in range(6):
        hazards = [x for x in levels if stop <= x < stop + p["clear_level_atr"] * a]
        rn = (stop // step) * step + step
        if rn - stop < p["clear_level_atr"] * a:
            hazards.append(rn)
        if not hazards:
            break
        stop = min(hazards) - p["clear_level_atr"] * a
    return stop
