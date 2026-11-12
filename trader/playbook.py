"""The playbook (r68): trend awareness, the opening, exits by context, and self-tuning from shadow trades.

Built from the 11-06/11-09/11-10 analyses (72 stocks, 1-min and 5-min Robinhood bars, spread charged):
- The kind of day decides what works. Up days paid for patience (holding 15 min before judging, wide
  trails, holding opening breakouts to the close); the down day punished everything, fast exits least.
- The money on up days was made at the open: opening-range breakouts in stocks gapping up >= 1% averaged
  +2.4%/trade (41 trades, both up days positive); buying the premarket gappers at 9:25 +1.6%/trade.
  Holding to 15:55 beat taking profits at 11:00/12:30 and beat tight trails; a 3% stop beat 1.5%.
- Extended hours and down days had no edge after the spread; they are traded small and defensively
  (few positions, tightest spreads, bid orders, fast exits) so the trader keeps learning at low cost.
Nothing here switches trading off: risk is managed by size, number of positions, stops and order type.
"""
from __future__ import annotations

# ---------------------------------------------------------------- day type (trend awareness)
UP_BREADTH, DOWN_BREADTH = 0.55, 0.40      # share of watched stocks above yesterday's close
SPY_DOWN_PCT = -0.3                        # SPY this far down on the day = down day, whatever the breadth
CONFIRM_READINGS = 2                       # a new day type needs 2 readings in a row (every 5 min)


MACRO_STRONG = 0.5                         # (r69) macro risk-appetite score this strong tips the day


def classify(breadth: float | None, spy_pct: float | None, macro: float | None = None) -> str:
    """'up', 'down' or 'neutral' from breadth, SPY's day change and (r69) the macro risk-appetite score.
    Down: breadth <= 40%, SPY <= -0.3%, or macro <= -0.5. Up: breadth >= 55% with SPY >= 0 and macro not
    risk-off, or macro >= +0.5 with breadth >= 45%. Without breadth, a strong macro score decides."""
    if breadth is None:
        if macro is not None and macro >= MACRO_STRONG:
            return "up"
        if macro is not None and macro <= -MACRO_STRONG:
            return "down"
        return "neutral"
    if breadth <= DOWN_BREADTH or (spy_pct is not None and spy_pct <= SPY_DOWN_PCT) \
            or (macro is not None and macro <= -MACRO_STRONG):
        return "down"
    if (breadth >= UP_BREADTH and (spy_pct is None or spy_pct >= 0) and (macro is None or macro > -0.2)) \
            or (macro is not None and macro >= MACRO_STRONG and breadth >= 0.45):
        return "up"
    return "neutral"


def update_daytype(st: dict, reading: str, cycle: str) -> tuple[str, bool]:
    """Hysteresis: the day type changes only after CONFIRM_READINGS agreeing readings. A new trading
    day starts from the first reading. Returns (day type, changed)."""
    if st.get("cycle") != cycle:
        st.clear()
        st.update({"cycle": cycle, "type": reading, "pending": None, "count": 0})
        return reading, True
    if reading == st.get("type"):
        st["pending"], st["count"] = None, 0
        return st["type"], False
    if reading == st.get("pending"):
        st["count"] += 1
    else:
        st["pending"], st["count"] = reading, 1
    if st["count"] >= CONFIRM_READINGS:
        st["type"], st["pending"], st["count"] = reading, None, 0
        return reading, True
    return st["type"], False


# ---------------------------------------------------------------- modes and limits
MAX_POSITIONS = {"full": 15, "defensive": 3}
# (r94, user: trade more at 10:00-11:30) on up/neutral days the morning window watches twice the candidates and
# rescans twice as often. Down / risk-off days are unchanged (11-10 morning: 13 trades -$8.55).
MORNING = (10 * 60, 11 * 60 + 30)
MORNING_MAX_PICKS, MORNING_RESCAN_SECONDS = 10, 30


def morning_boost(hm: int, md: str, session: str | None) -> bool:
    return session == "regular" and md == "full" and MORNING[0] <= hm < MORNING[1]
PREMARKET_STARTERS = 3                      # premarket positioning: the 3 strongest gappers
GAP_MIN_PCT = 1.0
ORB_RANGE_MIN = 15                          # (r79) opening range 9:30-9:45 (5 min: the opening dip hit 6 stops on 11-11)
DIP_MIN_PCT = 0.5                           # (r79) risk-on opening: a gapper must dip this far below its 9:30 price
DIP_RECLAIM_PCT = 0.3                       # ... and bounce this far off the dip low (buy the reclaim, not the fall)
DIP_MAX_ABOVE_OPEN_PCT = 0.2                # ... while still at/below the 9:30 price (buying the dip, not a chase)
DIP_STOP_BUFFER_PCT = 0.5                   # stop this far below the dip low (max ORB_MAX_RISK_PCT)
DIP_UNTIL_HM = 10 * 60 + 30
# (r80) opening tiers by the strength of the macro risk-on signal (replays 10-29..11-11, gappers' dip buys):
# premarket reading (9:00-9:29) >= +0.6 and still >= +0.3 at the buy: dip buys paid on all 5 such days
# (11-03 +0.76%, 11-04 +0.56%, 11-06 +2.01%, 11-09 +2.46%, 11-11 +0.19%/trade). 11-02 reached +0.6 only at the
# open (premarket +0.2) and faded: 13 of 15 dip buys stopped. Risk-off opens (<= -0.5: 10-30, 11-05, 11-10):
# dip buys lost (-0.8%, -1.2%) and 11-10's 9:45-10:32 entries nearly all lost; QQQ's low came at 12:45.
TIER_STRONG_PM, TIER_STRONG_NOW = 0.6, 0.3
TIER_RISKOFF = -0.5
STABLE_MIN = 30                             # risk-off open: new regular-hours buys wait until QQQ holds above
STABLE_BOUNCE_PCT = 0.1                     # its session low for 30 min and is >= 0.1% above it


def open_tier(pm: float | None, now: float | None, daytype: str) -> str:
    """(r80) 'strong' (buy the opening dip), 'riskoff' (no opening setups; wait for QQQ to stabilize) or
    'normal' (15-min range breakouts) from the premarket and current macro scores."""
    if (pm is not None and pm <= TIER_RISKOFF) or (now is not None and now <= TIER_RISKOFF):
        return "riskoff"
    if pm is not None and now is not None and pm >= TIER_STRONG_PM and now >= TIER_STRONG_NOW and daytype != "down":
        return "strong"
    return "normal"


# (r81) 6 pm ET: /ES and /NQ reopen. QQQ (no futures quotes via the MCP) 18:00-18:45, 10-29..11-10: dipped
# -0.1..-0.95% and was back above its 17:55 price by 19:00 on 4 evenings (11-02, 11-05, 11-09, 11-10: fake
# dips), kept drifting down on 2 (11-03, 11-04, both risk-on days). So risk-on alone doesn't make it a fake
# dip; the reclaim does. New buys wait from 18:00 until QQQ reclaims its 17:55 price after a dip, or holds 30
# min above its post-18:00 low, or 15 min pass without a dip.
REOPEN_REF_FROM, REOPEN_HM, REOPEN_UNTIL = 17 * 60 + 50, 18 * 60, 20 * 60
REOPEN_DIP_PCT = 0.1
REOPEN_CALM_MIN = 15


def reopen(st: dict, px: float | None, hm: int, t: float, day: str) -> tuple[bool, str | None]:
    """(r81) The futures reopen at 18:00 ET from QQQ quotes. Returns (new buys wait, event or None)."""
    if st.get("day") != day:
        st.clear()
        st.update({"day": day, "ref": None, "lo": None, "lo_t": None, "state": "idle"})
    if not px:
        return st["state"] in ("idle", "dip") and st["ref"] is not None and REOPEN_HM <= hm < REOPEN_UNTIL, None
    if REOPEN_REF_FROM <= hm < REOPEN_HM:
        st["ref"] = px
        return False, None
    if not (REOPEN_HM <= hm < REOPEN_UNTIL) or st["ref"] is None or st["state"] == "released":
        return False, None
    if st["lo"] is None or px < st["lo"]:
        st["lo"], st["lo_t"] = px, t
    if st["state"] == "idle":
        if px <= st["ref"] * (1 - REOPEN_DIP_PCT / 100):
            st["state"] = "dip"
            return True, "reopen_dip"
        if hm >= REOPEN_HM + REOPEN_CALM_MIN:
            st["state"] = "released"
            return False, "reopen_calm"
        return True, None
    if px >= st["ref"]:
        st["state"] = "released"
        return False, "reopen_reclaimed"
    if t - st["lo_t"] >= STABLE_MIN * 60 and px >= st["lo"] * (1 + STABLE_BOUNCE_PCT / 100):
        st["state"] = "released"
        return False, "reopen_stabilized"
    return True, None


def stabilized(st: dict, px: float | None, t: float, regular: bool, cycle: str) -> bool:
    """(r80) QQQ has held above its regular-hours low for STABLE_MIN minutes and is >= STABLE_BOUNCE_PCT above
    it. `st` keeps the low and when it was made."""
    if st.get("cycle") != cycle:
        st.clear()
        st.update({"cycle": cycle, "lo": None, "lo_t": None})
    if not regular or not px:
        return False
    if st["lo"] is None or px < st["lo"]:
        st["lo"], st["lo_t"] = px, t
    return t - st["lo_t"] >= STABLE_MIN * 60 and px >= st["lo"] * (1 + STABLE_BOUNCE_PCT / 100)
ORB_UNTIL_HM = 11 * 60
ORB_MAX_RISK_PCT = 3.0
PREMARKET_WINDOW = (9 * 60 + 20, 9 * 60 + 30)
PREMARKET_STRONG_FROM = 9 * 60               # (r93) 9:00-9:29 macro >= TIER_STRONG_PM: starters from 9:00
PM_EARLY_UNTIL, PM_EARLY_MAX_POS = 8 * 60, 2  # (r93) 4:00-8:00: at most 2 positions opened in premarket
PM_RISKOFF_MAX_POS = 1                       # (r93) 9:00-9:29 macro <= TIER_RISKOFF: at most 1


def starter_from(pm: float | None) -> int:
    """(r93) When premarket gap starters begin: 9:00 on a strong premarket reading, else 9:20."""
    return PREMARKET_STRONG_FROM if pm is not None and pm >= TIER_STRONG_PM else PREMARKET_WINDOW[0]
# (r79) exits are signals only, no time limits (user, 11-11): profit-lock ladder + market rollover trail
LOCK_BE_AT, LOCK_BE_KEEP = 2.0, 0.2         # best gain >= 2%: stop at entry +0.2% (a +2% trade never becomes a loss)
LOCK_AT, LOCK_KEEP = 3.0, 0.7               # best gain >= 3%: keep 70% of the best gain (ARM 11-11: no shake-out)
ROLL_MIN_RUN_PCT = 0.3                      # rollover: QQQ first rallied this far above its 9:30 price ...
ROLL_OFF_HIGH_PCT = 0.25                    # ... then fell this far below its day high (11-11: 14:00-14:05)
ROLL_TRAIL_PCT = 0.5                        # in a rollover, winners trail 0.5% under the price
ROLL_MIN_GAIN_PCT = 0.5                     # ... once up at least this much (losers keep their own stops)
PASSIVE_WAIT_MIN = {"regular": 1, "extended": 3}   # bid orders: cancel if not filled in time


def mode(group: str, daytype: str) -> str:
    """'full' (regular hours, up/neutral day) or 'defensive' (down day, or any extended session)."""
    return "full" if group == "regular" and daytype in ("up", "neutral") else "defensive"


def entry_kind(group: str, daytype: str) -> str:
    return "momentum" if mode(group, daytype) == "full" else "defensive"


# ---------------------------------------------------------------- exit policies (live and shadow)
POLICIES = {
    # wait 15 min before judging; then cut at -0.5% or trail 1% under the price; -1% emergency (r79: no 2 h limit)
    "patient": {"emerg": -1.0, "judge": 15, "cut": -0.5, "trail": 1.0},
    # judge after 1 min: cut at -0.2% or trail 0.5% (regular hours, weak days)
    "fast": {"emerg": -1.0, "judge": 1, "cut": -0.2, "trail": 0.5},
    # extended hours: judge after 3 min, cut at a loss, trail 0.1%
    "fast_ext": {"emerg": -1.0, "judge": 3, "cut": 0.0, "trail": 0.1},
    # (r91) overnight: give the trade an hour (stop -0.6% meanwhile), then sell a loser or trail 0.5%.
    # Shadow 11-10/11-11 (100 overnight signals): fast_ext -0.18%/trade (9% won), 60-min holds -0.05..-0.08%.
    "ext_slow": {"emerg": -0.6, "judge": 60, "cut": 0.0, "trail": 0.5},
    # opening trades (name kept for the shadow history): structural stop (range/dip low, max -3%), then the
    # profit-lock ladder and the rollover trail; r79: no longer sold at 15:55
    "hold_close": {"stop_pct": ORB_MAX_RISK_PCT},
    # (r93) premarket: hold into the open with a -1% stop (+ profit lock); from 10:00 in regular hours judged
    # like patient (cut <= -0.5%, trail 1%). Shadow 11-11 premarket: hold-to-open +0.48%/trade, fast_ext -0.27%.
    "pm_hold": {"stop_pct": 1.0, "after_hm": 10 * 60},
    # (r95, user) cautious days (risk-off / down / neutral), regular hours: a long needs instant direction.
    # Stop -0.3% from the start; not up after 2 min -> out; best >= +0.2% -> stop to break-even (+0.02%);
    # best >= +0.4% -> trail 0.25% under the best; out after 30 min at most. Re-entry lower on a reversal.
    "tight": {"stop": -0.3, "judge": 2, "be_at": 0.2, "be_keep": 0.02, "trail_at": 0.4, "trail": 0.25, "max_min": 30},
}
CANDIDATES = {"momentum": ["patient", "fast", "fast_ext", "ext_slow"],
              "defensive": ["fast", "fast_ext", "patient", "ext_slow", "pm_hold"],
              "orb": ["hold_close", "patient"], "premarket": ["hold_close", "patient"],
              "dip": ["hold_close", "patient"]}


def default_policy(kind: str, group: str, window: str | None = None) -> str:
    if kind in ("orb", "premarket", "dip"):
        return "hold_close"
    if kind == "momentum":
        return "patient"
    if group != "regular" and window == "overnight":
        return "ext_slow"                       # (r91)
    if group != "regular" and window == "premarket":
        return "pm_hold"                        # (r93)
    return "fast" if group == "regular" else "fast_ext"


REENTRY_LOWER_PCT = 0.5                     # (r95) cautious day: back in only this far under the last exit


def lock_stop(entry: float, best: float, px: float, roll: bool, ps: dict) -> float | None:
    """(r79) Profit protection shared by every policy, signals only: breakeven+ once the best gain is 2%,
    70% of the best gain once it is 3%, and in a market rollover a 0.5% trail under the price for any
    trade up 0.5% or more. Ratchets up in `ps["lock"]`; None until one applies."""
    g = (best / entry - 1) * 100
    lock = ps.get("lock")
    cand = []
    if g >= LOCK_BE_AT:
        cand.append(entry * (1 + LOCK_BE_KEEP / 100))
    if g >= LOCK_AT:
        cand.append(entry + LOCK_KEEP * (best - entry))
    if roll and (px / entry - 1) * 100 >= ROLL_MIN_GAIN_PCT:
        cand.append(px * (1 - ROLL_TRAIL_PCT / 100))
    if cand:
        lock = max([lock or 0.0] + cand)
        ps["lock"] = lock
    return lock


def policy_exit(name: str, entry: float, px: float, held_min: float, now_hm: int, ps: dict,
                stop_px: float | None = None, regular_now: bool = True, roll: bool = False) -> str | None:
    """Reason to sell under one exit policy, or None. `ps` keeps the policy's state (trailing stop, best
    price, profit lock). (r79) Signals only: no time limits; `roll` = the market is rolling over."""
    P = POLICIES[name]
    ret = (px / entry - 1) * 100
    ps["best"] = max(ps.get("best", entry), px)
    lock = lock_stop(entry, ps["best"], px, roll, ps)
    if lock is not None and px <= lock:
        return (f"profit lock {lock:.2f} hit ({ret:+.2f}%, best {(ps['best'] / entry - 1) * 100:+.2f}%"
                + (", market rolling over)" if roll else ")"))
    if name == "tight":
        b = (ps["best"] / entry - 1) * 100
        stop, kind = entry * (1 + P["stop"] / 100), "stop"
        if b >= P["be_at"]:
            stop, kind = max(stop, entry * (1 + P["be_keep"] / 100)), "break-even stop"
        if b >= P["trail_at"] and ps["best"] * (1 - P["trail"] / 100) > stop:
            stop, kind = ps["best"] * (1 - P["trail"] / 100), "trailing stop"
        if stop > ps.get("stop", 0.0):
            ps["stop"], ps["stop_kind"] = stop, kind
        if px <= ps["stop"]:
            return f"{ps['stop_kind']} {ps['stop']:.2f} hit ({ret:+.2f}%, best {b:+.2f}%; cautious day)"
        if held_min >= P["judge"] and not ps.get("judged"):
            ps["judged"] = True
            if ret <= 0:
                return f"cut at {ret:+.2f}% after {P['judge']} min (no instant direction; cautious day)"
        if held_min >= P["max_min"]:
            return f"time: {P['max_min']} min max on a cautious day ({ret:+.2f}%)"
        return None
    if name in ("hold_close", "pm_hold"):
        stop = stop_px or entry * (1 - P["stop_pct"] / 100)
        if px <= stop:
            return f"stop {stop:.2f} hit ({ret:+.2f}%)"
        if name == "pm_hold" and regular_now and now_hm >= P["after_hm"]:
            return policy_exit("patient", entry, px, 10 ** 6, now_hm, ps.setdefault("after", {}), roll=roll)
        return None
    if held_min < P["judge"]:
        if ret <= P["emerg"]:
            return f"emergency stop {ret:+.2f}%"
        return None
    if not ps.get("judged"):
        ps["judged"] = True
        if ret <= P["cut"]:
            return f"cut at {ret:+.2f}% after {P['judge']} min (no follow-through)"
        ps["stop"] = px * (1 - P["trail"] / 100)
        return None
    ps["stop"] = max(ps.get("stop", 0.0), px * (1 - P["trail"] / 100))
    if px <= ps["stop"]:
        return f"trailing stop {P['trail']}% hit ({ret:+.2f}%)"
    return None


def protective(why: str) -> bool:
    """Every exit sells at once at the bid (stops, cuts and profit locks never wait for a better quote)."""
    return not why.startswith("time")


def rollover(st: dict, px: float | None, regular: bool, cycle: str) -> tuple[bool, bool]:
    """(r79) Market rollover from QQQ quotes in regular hours: QQQ rallied >= ROLL_MIN_RUN_PCT above its first
    regular-hours price, then fell >= ROLL_OFF_HIGH_PCT below its day high. Ends when QQQ makes a new high.
    `st` keeps the state. Returns (rolling over now, changed)."""
    if st.get("cycle") != cycle:
        st.clear()
        st.update({"cycle": cycle, "open": None, "hi": None, "on": False})
    if not regular or not px:
        return bool(st.get("on")), False
    if st["open"] is None:
        st["open"] = st["hi"] = px
    was = bool(st.get("on"))
    if px > st["hi"]:
        st["hi"], st["on"] = px, False
    elif st["hi"] >= st["open"] * (1 + ROLL_MIN_RUN_PCT / 100) and px <= st["hi"] * (1 - ROLL_OFF_HIGH_PCT / 100):
        st["on"] = True
    return st["on"], st["on"] != was


def on_daytype_change(policy: str, new_type: str) -> str:
    """When the day turns down: patient trades go fast; opening trades switch to patient judging."""
    if new_type == "down":
        return {"patient": "tight", "fast": "tight", "hold_close": "patient"}.get(policy, policy)
    if new_type == "neutral":
        return {"patient": "tight", "fast": "tight"}.get(policy, policy)     # (r95) cautious day
    return policy


# ---------------------------------------------------------------- self-tuning from shadow trades
MIN_SAMPLES = 50
SWITCH_MARGIN = 0.05                        # % per trade an alternative must beat the default by
RECENT = 300


def context_key(kind: str, group: str, daytype: str) -> str:
    return f"{kind}|{group}|{daytype}"


OWN_CONTEXT_WINDOWS = ("overnight", "premarket")   # (r91/r93) tuned on their own shadows


def choose(kind: str, group: str, daytype: str, shadow_recs: list, window: str | None = None) -> tuple[str, str]:
    """Live exit policy for a context: the default, unless an alternative's recent shadow average beats it
    by SWITCH_MARGIN with MIN_SAMPLES each. (r91) Overnight outside regular hours is its own context.
    Returns (policy, reason)."""
    dflt = default_policy(kind, group, window)
    on = group != "regular" and window in OWN_CONTEXT_WINDOWS
    recs = [r for r in shadow_recs if r.get("info", {}).get("kind") == kind and r["info"].get("group") == group
            and r["info"].get("daytype") == daytype
            and (not on or r["info"].get("window") == window)][-RECENT:]

    def avg(p):
        v = [r["res"][p] for r in recs if r.get("res", {}).get(p) is not None]
        return (sum(v) / len(v), len(v)) if len(v) >= MIN_SAMPLES else (None, len(v))
    base, n0 = avg(dflt)
    best, why = dflt, f"default ({n0} shadow results so far)"
    if base is None:
        return best, why
    for p in CANDIDATES.get(kind, []):
        if p == dflt:
            continue
        a, n = avg(p)
        if a is not None and a > base + SWITCH_MARGIN and (best == dflt or a > avg(best)[0]):
            best, why = p, f"shadow {a:+.3f}% vs default {base:+.3f}% (n={n})"
    if best == dflt:
        why = f"default holds: {base:+.3f}% (n={n0})"
    return best, why
